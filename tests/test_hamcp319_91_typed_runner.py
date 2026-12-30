"""HAMCP-319 section 5.1 ``91_typed_controls_verified_readback`` runner (offline).

Exercises ``scripts/exact_image_admission_91_typed.py`` with injected runners
only: no Docker, no network, no live system. The Core image comes from the
committed support window. Required negatives: a control not executed, not
verified or raising, a Core start failure, a port outside the lane's range and
a Core slot without a reviewed binding or digest each produce a ``failed`` file
and nonzero exit.
"""

from __future__ import annotations

import asyncio
import copy
import importlib.util
import io
import json
from contextlib import redirect_stdout
from pathlib import Path
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
for path in (ROOT / "scripts", ROOT / "hass_mcp_engineering_beta"):
    if str(path) not in sys.path:
        sys.path.insert(0, str(path))

SPEC = importlib.util.spec_from_file_location(
    "exact_image_admission_91_typed_under_test", ROOT / "scripts/exact_image_admission_91_typed.py")
typed = importlib.util.module_from_spec(SPEC)
sys.modules[SPEC.name] = typed
SPEC.loader.exec_module(typed)

import exact_image_admission_lanes as lanes  # noqa: E402

CASE_FILE = "91_typed_controls_verified_readback.json"


def verified(name: str) -> dict:
    return {"executed": True, "verified": True, "operations": [{"verified": True}]}


def runner_with(controls: dict, *, raise_exc: BaseException | None = None, seen=None):
    async def runner(plan):
        if seen is not None:
            seen.append(plan)
        plan.evidence["controls"].update(copy.deepcopy(controls))
        if raise_exc is not None:
            raise raise_exc
    return runner


class RunnerHarness(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="typed91-test-")
        self.cases = Path(self.temp.name) / "cases"
        self.environ = {"RUNNER_TEMP": self.temp.name}

    def tearDown(self):
        self.temp.cleanup()

    def run_main(self, runner, *, architecture="amd64", extra=(), environ=None, **kwargs):
        argv = ["--architecture", architecture, "--cases-dir", str(self.cases), *extra]
        with redirect_stdout(io.StringIO()):
            code = typed.main(argv, runner=runner, environ=self.environ if environ is None else environ, **kwargs)
        files = sorted(p.name for p in self.cases.glob("*"))
        self.assertEqual(files, [CASE_FILE], "exactly one case file is written")
        result = json.loads((self.cases / CASE_FILE).read_text(encoding="utf-8"))
        self.assertIn(result["status"], ("passed", "failed"), "never skipped")
        self.assertEqual(set(result), {"case", "status", "reason", "observed"})
        self.assertEqual(result["case"], "91_typed_controls_verified_readback")
        self.assertEqual(code == 0, result["status"] == "passed")
        return code, result

    def assert_failed(self, code, result, reason_fragment=""):
        self.assertNotEqual(code, 0)
        self.assertEqual(result["status"], "failed")
        self.assertTrue(result["reason"], "a failure carries a bounded fixed reason")
        self.assertLessEqual(len(result["reason"]), lanes.MAX_REASON)
        if reason_fragment:
            self.assertIn(reason_fragment, result["reason"])


class PassAndFailTests(RunnerHarness):
    def test_passes_only_when_all_three_controls_executed_and_verified(self):
        seen = []
        controls = {name: verified(name) for name in typed.CONTROLS}
        code, result = self.run_main(runner_with(controls, seen=seen))
        self.assertEqual(code, 0)
        self.assertEqual(result["status"], "passed")
        self.assertEqual(result["reason"], "")
        for name in typed.CONTROLS:
            self.assertTrue(result["observed"]["controls"][name]["verified"])
        self.assertEqual(len(seen), 1)
        self.assertEqual((result["observed"]["architecture"], result["observed"]["core_version"]),
                         ("amd64", seen[0].core["version"]))
        # The manifest writer loads the written file as a listed case of the lane.
        self.assertEqual(list(lanes.load_case_results(self.cases)), ["91_typed_controls_verified_readback"])
        self.assertIn("91_typed_controls_verified_readback", lanes.CASES["91_only"])

    def test_any_control_missing_not_executed_or_not_verified_fails(self):
        for name in typed.CONTROLS:
            for broken in (None, {"executed": False, "verified": False},
                           {"executed": True, "verified": False},
                           {"executed": False, "verified": True},
                           {"executed": "yes", "verified": True}):
                with self.subTest(control=name, broken=broken):
                    controls = {other: verified(other) for other in typed.CONTROLS}
                    if broken is None:
                        del controls[name]
                    else:
                        controls[name] = broken
                    code, result = self.run_main(runner_with(controls))
                    self.assert_failed(code, result, name)
                    if broken is None:
                        self.assertEqual(result["observed"]["controls"][name],
                                         {"executed": False, "verified": False})

    def test_raising_control_or_lane_failure_fails_with_bounded_category(self):
        controls = {name: verified(name) for name in typed.CONTROLS}
        for exc, fragment in ((lanes.LaneFailure("docker_pull_failed"), "lane refused: docker_pull_failed"),
                              (lanes.LaneFailure("docker_run_failed"), "lane refused: docker_run_failed"),
                              (lanes.LaneFailure("core_version_mismatch"), "lane refused: core_version_mismatch"),
                              (RuntimeError("synthetic secret-bearing text"), "lane error: RuntimeError"),
                              (asyncio.TimeoutError(), "lane error: TimeoutError")):
            with self.subTest(exc=type(exc).__name__, fragment=fragment):
                code, result = self.run_main(runner_with(controls, raise_exc=exc))
                self.assert_failed(code, result, fragment)
                self.assertNotIn("secret", result["reason"])

    def test_guarded_control_records_failure_and_does_not_hide_the_others(self):
        plan = typed.Plan("amd64", {}, 18423, Path(self.temp.name), "typed91-x")

        async def explode():
            plan.evidence["controls"]["fan"] = {"executed": True, "verified": False}
            raise lanes.LaneFailure("fan_turn_on_not_verified")

        async def crash():
            raise KeyError("x")

        async def scenario():
            await typed.guarded("fan", plan, explode())
            await typed.guarded("helper", plan, crash())
            plan.evidence["controls"]["power"] = verified("power")

        asyncio.run(scenario())
        self.assertEqual(plan.evidence["controls"]["fan"],
                         {"executed": True, "verified": False, "failure": "fan_turn_on_not_verified"})
        self.assertEqual(plan.evidence["controls"]["helper"],
                         {"executed": False, "verified": False, "failure": "KeyError"})
        self.assertEqual(typed.evaluate(plan.evidence["controls"])[0], "failed")

    def test_core_start_failure_in_real_runner_shape_fails(self):
        # The runner fails before any control: nothing executed, file is failed.
        for category in ("docker_pull_failed", "docker_run_failed", "core_fixture_entities_unavailable",
                         "core_version_mismatch"):
            with self.subTest(category=category):
                code, result = self.run_main(runner_with({}, raise_exc=lanes.LaneFailure(category)))
                self.assert_failed(code, result, category)
                self.assertFalse(any(c["executed"] for c in result["observed"]["controls"].values()))

    def test_sigterm_runs_runner_cleanup_and_writes_failed(self):
        import os
        import signal
        cleaned = []

        async def runner(plan):
            plan.evidence["controls"]["power"] = verified("power")
            try:
                os.kill(os.getpid(), signal.SIGTERM)
                await asyncio.sleep(5)
            finally:
                cleaned.append(True)

        before = signal.getsignal(signal.SIGTERM)
        code, result = self.run_main(runner)
        self.assert_failed(code, result, "lane refused: lane_terminated")
        self.assertEqual(cleaned, [True])
        self.assertIs(signal.getsignal(signal.SIGTERM), before)

    def test_docker_disk_preflight_refuses_before_any_pull(self):
        from unittest import mock
        calls = []

        def fake_docker(*args, **kwargs):
            calls.append(args)
            return mock.Mock(stdout="/var/lib/docker\n", returncode=0)

        with mock.patch.object(typed, "docker", fake_docker):
            with self.assertRaises(lanes.LaneFailure) as caught:
                typed.docker_disk_preflight(lambda path: typed.MIN_DOCKER_FREE_BYTES - 1)
            self.assertEqual(str(caught.exception), "docker_disk_insufficient")
            self.assertEqual(typed.docker_disk_preflight(lambda path: typed.MIN_DOCKER_FREE_BYTES),
                             typed.MIN_DOCKER_FREE_BYTES)
        self.assertEqual(calls, [("info", "--format", "{{.DockerRootDir}}")] * 2)


class PortTests(RunnerHarness):
    def test_the_core_port_must_be_inside_18400_18499(self):
        for extra in (["--core-port", "18123"], ["--core-port", "18399"], ["--core-port", "18500"]):
            with self.subTest(extra=extra):
                called = []
                code, result = self.run_main(runner_with({}, seen=called), extra=extra)
                self.assert_failed(code, result, "port_outside_18400_18499")
                self.assertEqual(called, [], "the lane never starts on refused ports")

    def test_the_configured_port_reaches_the_plan(self):
        seen = []
        self.run_main(runner_with({}, seen=seen), extra=["--core-port", "18401"])
        self.assertEqual(seen[0].core_port, 18401)


class CoreImageAndGateTests(RunnerHarness):
    def test_core_image_is_the_reviewed_digest_pinned_support_window_slot(self):
        seen = []
        self.run_main(runner_with({}, seen=seen))
        core = seen[0].core
        import support_window
        current = support_window.load()["core"]["current"]
        self.assertEqual(core["image"], "ghcr.io/home-assistant/home-assistant:"
                         f"{current['version']}@{current['image_index_digest']}")
        self.assertRegex(core["image_index_digest"], r"^sha256:[0-9a-f]{64}$")

    def test_core_slot_without_typed_binding_or_digest_is_refused(self):
        import support_window
        window = support_window.load()
        cases = {
            "core_binding_unreviewed": {"version": window["core"]["current"]["version"],
                                        "image_index_digest": "sha256:" + "0" * 64},
            "core_image_not_digest_pinned": {"version": window["core"]["current"]["version"],
                                             "image_index_digest": "latest"},
        }
        for category, current in cases.items():
            with self.subTest(category=category):
                changed = copy.deepcopy(window)
                changed["core"]["current"] = current
                called = []
                code, result = self.run_main(runner_with({}, seen=called), window_loader=lambda: changed)
                self.assert_failed(code, result, category)
                self.assertEqual(called, [])

    def test_ci_job_gate(self):
        controls = {name: verified(name) for name in typed.CONTROLS}
        called = []
        code, result = self.run_main(runner_with(controls, seen=called),
                                     environ={"GITHUB_ACTIONS": "true", "GITHUB_JOB": "other-job"})
        self.assert_failed(code, result, "not_exact_image_admission_lanes_job")
        self.assertEqual(called, [])
        code, result = self.run_main(runner_with(controls),
                                     environ={"GITHUB_ACTIONS": "true",
                                              "GITHUB_JOB": "exact-image-admission-lanes",
                                              "RUNNER_TEMP": self.temp.name})
        self.assertEqual((code, result["status"]), (0, "passed"))


class ObserverAndControlTests(unittest.TestCase):
    def test_observer_counts_only_issued_call_service_commands_per_family(self):
        class Client:
            async def command(self, payload):
                if payload.get("refuse"):
                    raise RuntimeError("refused")
                return {"ok": True}

        evidence = {"controls": {}}
        observer = typed.Observer(evidence)
        client = Client()
        observer.wrap_command(client, "fan")

        async def scenario():
            await client.command({"type": "get_services"})
            await client.command({"type": "call_service"})
            with self.assertRaises(RuntimeError):
                await client.command({"type": "call_service", "refuse": True})

        asyncio.run(scenario())
        # The service-table read is not a write; the failed command still counts
        # as issued and is recorded incomplete.
        self.assertEqual(observer.writes("fan"), 2)
        self.assertEqual(observer.writes("power"), 0)
        self.assertEqual([item["tool"] for item in observer.exchanges],
                         ["get_services", "call_service", "call_service"])
        self.assertEqual([item["complete"] for item in observer.exchanges], [True, True, False])

    def fan_scenario(self, *, writes_per_call=1, duplicate_writes=0, readback_state="on", state="succeeded_verified",
                     contract=None):
        from ha_mcp_engineering.fan.contracts import FAN_NATIVE_CONTRACT
        contract = contract or FAN_NATIVE_CONTRACT
        evidence = {"controls": {}}
        observer = typed.Observer(evidence)
        plan = typed.Plan("amd64", {"version": "2026.10.1"}, 18423, Path("."), "typed91-x", evidence)
        seen = {}

        class Locks:
            def records(self):
                return []

        class Service:
            locks = Locks()

            def health(self):
                return {"nonterminal_tasks": 0, "fallback_count": 0}

            async def control(self, request):
                key = request.operation_id
                first = key not in seen
                for _ in range(writes_per_call if first else duplicate_writes):
                    observer.exchanges.append({"provider": "fan", "tool": "call_service", "sent": True,
                                               "complete": True})
                seen.setdefault(key, {"state": state, "terminal": True, "provider_attempt_count": 1,
                                      "dispatch_intent_recorded": True, "provider": "upstream_typed_fan",
                                      "provider_contract": contract, "core_binding": {"version": "2026.10.1"},
                                      "action": request.action})
                return dict(seen[key])

        class Rest:
            def __init__(self):
                self.current = {"state": "off", "attributes": {"percentage": 0}}

            async def request(self, method, path):
                return self.current

        rest = Rest()
        service = Service()
        original = service.control

        async def control(request):
            receipt = await original(request)
            on = request.action != "turn_off"
            rest.current = {"state": (readback_state if on else "off"),
                            "attributes": {"percentage": request.percentage if on else 0}}
            return receipt
        service.control = control

        class Telemetry:
            pass

        asyncio.run(typed.guarded("fan", plan, typed.fan_control(plan, service, rest, Telemetry(), observer)))
        return evidence["controls"]["fan"]

    def test_fan_control_verifies_single_dispatch_and_independent_readback(self):
        record = self.fan_scenario()
        self.assertEqual((record["executed"], record["verified"]), (True, True))
        self.assertEqual([op["action"] for op in record["operations"]], ["turn_on", "set_percentage", "turn_off"])
        self.assertTrue(all(op["core_service_commands"] == 1 and op["duplicate_core_service_commands"] == 0
                            for op in record["operations"]))

    def test_fan_control_refuses_duplicate_dispatch_missing_write_drift_and_bad_readback(self):
        from ha_mcp_engineering.fan.contracts import FAN_SEMANTIC_CONTRACTS
        FAN_RETIRED_CONTRACT = FAN_SEMANTIC_CONTRACTS["9.2.0"]
        for label, kwargs in (("duplicate", {"duplicate_writes": 1}), ("no_write", {"writes_per_call": 0}),
                              ("double_write", {"writes_per_call": 2}), ("readback", {"readback_state": "off"}),
                              ("unverified", {"state": "changed_unverified"}),
                              ("contract_drift", {"contract": "ha-mcp-8.5.0-single-fan-v1"}),
                              ("retired_contract", {"contract": FAN_RETIRED_CONTRACT})):
            with self.subTest(label=label):
                record = self.fan_scenario(**kwargs)
                self.assertTrue(record["executed"])
                self.assertFalse(record["verified"])
                self.assertEqual(record["failure"], "fan_turn_on_not_verified")


if __name__ == "__main__":
    unittest.main()
