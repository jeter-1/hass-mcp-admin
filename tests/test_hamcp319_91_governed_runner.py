"""HAMCP-319 #407 Part C (F2): governed dashboard and public typed evidence (offline).

Exercises ``scripts/exact_image_admission_91_governed.py`` with injected
runners only: no Docker, no network, no live system. Every required operation
of ``91_governed_dashboard_verified_readback`` and
``91_typed_public_verified_readback`` is broken one at a time -- omitted,
failed, readback mismatch, and (for the dashboard) any peer setter or guide call -- and
each break is followed end to end: runner command -> case file -> lane
manifest -> gate, which must report the case failed, the 91_only lane FAIL and
91_only NOT ACCEPTED. Forged ``passed`` case files and forged manifests are
refused by the manifest writer and the gate respectively.
"""

from __future__ import annotations

import copy
import hashlib
import io
import json
from contextlib import redirect_stdout
from pathlib import Path
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
for _path in (ROOT / "tests", ROOT / "scripts", ROOT / "hass_mcp_engineering_beta"):
    if str(_path) not in sys.path:
        sys.path.insert(0, str(_path))

from support import governed91_evidence as ev  # noqa: E402
from support.support_window_matrix import registry_matrix, support_window  # noqa: E402

import exact_image_admission_lanes as lanes  # noqa: E402

governed = ev.governed
COMMIT = "e" * 40
DASH, TYPED = governed.CASE_DASHBOARD, governed.CASE_TYPED

# One "the operation itself failed" break per required operation.
DASHBOARD_FAILED = {
    "dashboard_list": {"success": False},
    "dashboard_get": {"success": False},
    "dashboard_plan": {"success": False},
    "dashboard_apply_before_approval_refused": {"success": True, "error_code": None},
    "dashboard_approval_request": {"success": False},
    "dashboard_ingress_non_supervisor_refused": {"http_status": 200},
    "dashboard_ingress_approval": {"rounds": [{"get_status": 200, "post_status": 200, "decision": "denied"}]},
    "dashboard_apply": {"success": False},
    "dashboard_peer_unused_for_write": None,  # failure is in the peer log: a setter call happened
    "dashboard_verify": {"task_state": "verification_failed"},
    "dashboard_core_readback": None,  # failure: Core readback unavailable
}
# One readback that disagrees with what the operation claims (digest recomputed, so it binds).
DASHBOARD_MISMATCH = {
    "dashboard_list": ["energy"],
    "dashboard_get": copy.deepcopy(governed.PATCHED_CONFIG),
    "dashboard_plan": {"plan_status": "approved", "plan_read_ok": True},
    "dashboard_apply_before_approval_refused": {"plan_status": "awaiting_approval", "plan_read_ok": True,
                                                "setter_calls": 1},
    "dashboard_approval_request": {"plan_status": "approved", "plan_read_ok": True},
    "dashboard_ingress_non_supervisor_refused": {"plan_status": "approved", "plan_read_ok": True},
    "dashboard_ingress_approval": {"plan_status": "awaiting_approval", "plan_read_ok": True},
    "dashboard_apply": {"setter_calls": 1},
    "dashboard_peer_unused_for_write": ev.bps_log(setters=1),
    "dashboard_verify": copy.deepcopy(governed.SEED_CONFIG),
    "dashboard_core_readback": copy.deepcopy(governed.SEED_CONFIG),
}


def rebuild(case: str, specs: dict, core_version: str) -> list[dict]:
    return ev.records(case, specs, core_version=core_version)


def omitted(case: str, op: str, core_version: str) -> list[dict]:
    return [r for r in ev.records(case, core_version=core_version) if r["id"] != op]


def is_typed(case: str) -> bool:
    return case not in governed.DASHBOARD_CASES


def failed(case: str, op: str, core_version: str) -> list[dict]:
    specs = ev.specs_for(case, core_version)
    if is_typed(case):
        specs[op]["facts"]["success"] = False
    elif op == "dashboard_peer_unused_for_write":
        specs[op]["readback"] = ev.bps_log(setters=1)
    elif op == "dashboard_core_readback":
        specs[op]["readback"] = None
    else:
        specs[op]["facts"].update(copy.deepcopy(DASHBOARD_FAILED[op]))
    return rebuild(case, specs, core_version)


def mismatched(case: str, op: str, core_version: str) -> list[dict]:
    specs = ev.specs_for(case, core_version)
    if is_typed(case):
        specs[op]["readback"] = dict(specs[op]["readback"], state="unavailable")
    else:
        specs[op]["readback"] = copy.deepcopy(DASHBOARD_MISMATCH[op])
    return rebuild(case, specs, core_version)


def peer_used(core_version: str, case: str = DASH, **log) -> list[dict]:
    specs = ev.specs_for(case, core_version)
    specs["dashboard_peer_unused_for_write"]["readback"] = ev.bps_log(version=ev.version_of(case), **log)
    return rebuild(case, specs, core_version)


def other_results(row: dict) -> dict[str, dict]:
    """Every non-governed case of an active row, passed with matching identity."""

    results = {}
    for case in lanes.CASES[row["configuration"]]:
        if case.name in governed.REQUIRED_OPERATIONS:
            continue
        observed = {"negotiated_protocol": lanes.EXPECTED_PROTOCOL}
        if case.name.startswith("image_identity_"):
            role = case.name.removeprefix("image_identity_")
            peer = row["peers"][role]
            observed = {"role": role, "version": peer["upstream_version"],
                        "image_digest": peer["image_index_digest"],
                        "manifest_digest": peer["architecture_image_digests"]["linux/" + row["architecture"]],
                        "config_digest": "sha256:" + "d" * 64}
        results[case.name] = lanes.case_result(case.name, "passed", form=case.endpoint_form, observed=observed)
    return results


class Harness(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        sw = support_window()
        cls.matrix = sw.strict_full_matrix(sw.load(ROOT), "pr", registry_matrix())
        cls.core_version = __import__("exact_image_admission_91_typed").core_image()["version"]

    def setUp(self):
        # Re-entrant: sub-tests call setUp/tearDown for a fresh directory per break.
        if getattr(self, "temp", None) is not None:
            self.temp.cleanup()
        self.temp = tempfile.TemporaryDirectory(prefix="governed91-test-")
        self.base = Path(self.temp.name)

    def tearDown(self):
        self.temp.cleanup()

    def row(self, configuration="91_only", architecture="amd64") -> dict:
        return next(r for r in self.matrix["include"]
                    if (r["configuration"], r["architecture"]) == (configuration, architecture))

    def runner(self, evidence: dict, raise_exc: BaseException | None = None):
        async def run(plan):
            for key, value in copy.deepcopy(evidence).items():
                if isinstance(value, dict) and key in plan.evidence:
                    plan.evidence[key].update(value)
                else:
                    plan.evidence[key] = value
            if raise_exc is not None:
                raise raise_exc
        return run

    def command(self, evidence: dict, cases: Path, *, configuration="91_only", architecture="amd64",
                raise_exc=None, argv_extra=()) -> int:
        row = self.row(configuration, architecture)
        argv = ["--peers", json.dumps(row["peers"]), "--architecture", architecture, "--cases-dir", str(cases),
                "--configuration", configuration, "--expected-engineering-version", ev.ENGINEERING_VERSION,
                "--work-dir", str(self.base / "work"), *argv_extra]
        with redirect_stdout(io.StringIO()):
            return governed.main(argv, runner=self.runner(evidence, raise_exc), environ={})

    def good(self, configuration="91_only", **changes) -> dict:
        return ev.evidence(configuration, core_version=self.core_version, **changes)

    def evidence_for(self, evidence: dict, configuration: str, row: dict) -> dict:
        """The evidence under test for its configuration (architecture-bound); good evidence elsewhere."""

        if row["configuration"] != configuration:
            return self.good(row["configuration"], architecture=row["architecture"])
        evidence = copy.deepcopy(evidence)
        for section in evidence.get("stages", {}).values():
            ident = section.get("identity")
            # The synthetic identity names amd64; on the arm64 row the same deployment names arm64.
            if isinstance(ident, dict) and ident.get("architecture") == ev.ARCHITECTURE \
                    and row["architecture"] != ev.ARCHITECTURE:
                ident["architecture"] = row["architecture"]
        return evidence

    def pipeline(self, evidence: dict, *, configuration="91_only", forge=None) -> dict:
        """command -> case files -> write-manifest (every lane) -> gate; returns everything observed.

        ``evidence`` is the runner evidence of ``configuration``; the other
        governed configuration runs with fully passing evidence.
        """

        manifests_dir = self.base / "manifests"
        manifests_dir.mkdir(exist_ok=True)
        codes = {}
        case_files = {}
        for row in self.matrix["include"]:
            key = f"{row['configuration']}-{row['architecture']}"
            cases = self.base / "cases" / key
            cases.mkdir(parents=True)
            for name, value in other_results(row).items():
                lanes.write_json(cases / f"{name}.json", value)
            if row["configuration"] in governed.CONFIGURATIONS:
                code = self.command(self.evidence_for(evidence, configuration, row), cases,
                                    configuration=row["configuration"], architecture=row["architecture"])
                if row["configuration"] == configuration:
                    codes[key] = code
                    case_files[key] = {c: json.loads((cases / f"{c}.json").read_text())
                                       for c in governed.CASES_BY_CONFIGURATION[configuration]}
                    if forge is not None:
                        forge(cases)
            out = manifests_dir / f"{key}.json"
            with redirect_stdout(io.StringIO()):
                lanes.main(["write-manifest", "--row", json.dumps(row), "--engineering-commit", COMMIT,
                            "--cases-dir", str(cases), "--output", str(out)])
        summary = self.base / "gate.json"
        with redirect_stdout(io.StringIO()):
            gate_code = lanes.main(["gate", "--manifests-dir", str(manifests_dir), "--admission-matrix",
                                    json.dumps(self.matrix), "--engineering-commit", COMMIT,
                                    "--output", str(summary)])
        manifest = json.loads((manifests_dir / f"{configuration}-amd64.json").read_text())
        return {"codes": codes, "cases": case_files[f"{configuration}-amd64"], "manifest": manifest,
                "gate_code": gate_code, "gate": json.loads(summary.read_text()), "configuration": configuration}

    def assert_rejected(self, result: dict, case: str, fragment: str = ""):
        configuration = governed.CASE_STAGE[case].configuration
        self.assertEqual(result["configuration"], configuration)
        file = result["cases"][case]
        self.assertEqual(file["status"], "failed", file["reason"])
        self.assertIn(fragment, file["reason"])
        self.assertNotEqual(result["codes"][f"{configuration}-amd64"], 0)
        entry = next(c for c in result["manifest"]["cases"] if c["name"] == case)
        self.assertEqual(entry["status"], "failed")
        self.assertEqual(result["manifest"]["result"], "FAIL")
        self.assertEqual(result["gate"]["acceptance"][configuration], "NOT ACCEPTED")
        self.assertNotEqual(result["gate_code"], 0)


class PositiveTests(Harness):
    def test_every_required_operation_verified_is_accepted_end_to_end(self):
        result = self.pipeline(self.good())
        self.assertEqual(result["codes"], {"91_only-amd64": 0, "91_only-arm64": 0})
        for case in governed.CASES:
            self.assertEqual(result["cases"][case]["status"], "passed", result["cases"][case]["reason"])
            self.assertEqual(result["cases"][case]["endpoint_form"], "strict_full")
            self.assertEqual(result["cases"][case]["observed"]["negotiated_protocol"], ev.PROTOCOL)
            entry = next(c for c in result["manifest"]["cases"] if c["name"] == case)
            self.assertEqual([o["id"] for o in entry["operations"]], list(governed.REQUIRED_OPERATIONS[case]))
            self.assertTrue(all(o["verified"] for o in entry["operations"]))
        self.assertEqual(result["manifest"]["result"], "PASS")
        self.assertEqual(result["gate"]["errors"], [])
        self.assertEqual(set(result["gate"]["acceptance"].values()), {"ACCEPTED"})
        self.assertEqual(result["gate_code"], 0)

    def test_required_case_rows_are_listed_in_the_91_only_lane(self):
        names = lanes.case_names("91_only")
        for case in governed.CASES:
            self.assertIn(case, names)
            self.assertEqual(lanes.case_form("91_only", case), "strict_full")
        self.assertNotIn("91_parity_dashboard_gateway_acceptance", names)
        self.assertIn("91_parity_read_gateway_acceptance", names)

    def test_missing_governed_case_file_is_not_executed_and_not_accepted(self):
        def drop(cases):
            (cases / f"{TYPED}.json").unlink()
        result = self.pipeline(self.good(), forge=drop)
        entry = next(c for c in result["manifest"]["cases"] if c["name"] == TYPED)
        self.assertEqual(entry["status"], "not_executed")
        self.assertEqual(result["gate"]["acceptance"]["91_only"], "NOT ACCEPTED")
        self.assertTrue(any("listed but not executed" in e for e in result["gate"]["errors"]))

    def test_high_consequence_helper_confirmation_still_actionable_when_exact(self):
        # A safety-critical confirmation is disclosed and acknowledged; the exact operation
        # remains actionable and is verified on its own execution contract.
        specs = ev.specs_for(TYPED, self.core_version)
        specs["helper_input_number_set_value"]["facts"]["confirmation_reason"] = "safety_critical_helper"
        result = self.pipeline(self.good(typed=rebuild(TYPED, specs, self.core_version)))
        self.assertEqual(result["cases"][TYPED]["status"], "passed", result["cases"][TYPED]["reason"])


class RequiredOperationNegativeTests(Harness):
    """(a) omitted, (b) failed, (c) readback mismatch for EVERY required operation, end to end."""

    def run_break(self, case: str, operations: list[dict]) -> dict:
        changes = {"dashboard": operations} if case == DASH else {"typed": operations}
        return self.pipeline(self.good(**changes))

    def test_each_omitted_operation_fails_the_case_and_the_gate(self):
        for case in governed.CASES:
            for op in governed.REQUIRED_OPERATIONS[case]:
                with self.subTest(case=case, op=op):
                    self.setUp()
                    try:
                        result = self.run_break(case, omitted(case, op, self.core_version))
                        self.assert_rejected(result, case, f"operation {op} was not executed")
                    finally:
                        self.tearDown()

    def test_each_failed_operation_fails_the_case_and_the_gate(self):
        for case in governed.CASES:
            for op in governed.REQUIRED_OPERATIONS[case]:
                with self.subTest(case=case, op=op):
                    self.setUp()
                    try:
                        result = self.run_break(case, failed(case, op, self.core_version))
                        self.assert_rejected(result, case, f"operation {op}:")
                    finally:
                        self.tearDown()

    def test_each_readback_mismatch_fails_the_case_and_the_gate(self):
        for case in governed.CASES:
            for op in governed.REQUIRED_OPERATIONS[case]:
                with self.subTest(case=case, op=op):
                    self.setUp()
                    try:
                        result = self.run_break(case, mismatched(case, op, self.core_version))
                        self.assert_rejected(result, case, f"operation {op}:")
                    finally:
                        self.tearDown()

    def test_a_peer_setter_or_guide_call_fails_the_dashboard_case_and_the_gate(self):
        # HAMCP-641: the governed apply is the native Core save, so the ha-mcp peer must see no
        # setter call and no guide read. Every shape of peer write traffic is refused.
        variants = {
            "setter only": {"guide": False, "setters": 1},
            "guide only": {"guide": True, "setters": 0},
            "guide and setter": {"guide": True, "setters": 1},
            "two setters": {"guide": False, "setters": 2},
        }
        for label, log in variants.items():
            with self.subTest(variant=label):
                self.setUp()
                try:
                    result = self.run_break(DASH, peer_used(self.core_version, **log))
                    self.assert_rejected(result, DASH, "dashboard setter or guide call")
                finally:
                    self.tearDown()

    def test_an_unreadable_peer_log_fails_the_dashboard_case(self):
        specs = ev.specs_for(DASH, self.core_version)
        specs["dashboard_peer_unused_for_write"]["readback"] = {"not": "a list"}
        result = self.run_break(DASH, rebuild(DASH, specs, self.core_version))
        self.assert_rejected(result, DASH, "peer request log is unreadable")

    def test_a_native_apply_with_an_unused_peer_passes_the_peer_check(self):
        self.assertIsNone(governed.peer_unused_problem([]))
        self.assertIsNone(governed.peer_unused_problem([{"tool": "ha_get_dashboard_config", "status": 200}]))

    def test_duplicated_or_unknown_operation_fails(self):
        records = ev.records(TYPED, core_version=self.core_version)
        result = self.run_break(TYPED, records + [copy.deepcopy(records[0])])
        self.assert_rejected(result, TYPED, "recorded more than once")
        self.tearDown()
        self.setUp()
        extra = copy.deepcopy(records[0])
        extra["id"] = "power_light_toggle"
        result = self.run_break(TYPED, records + [extra])
        self.assert_rejected(result, TYPED, "unexpected operation")


class BindingNegativeTests(Harness):
    def test_readback_digest_must_bind_the_recorded_readback(self):
        records = ev.records(DASH, core_version=self.core_version)
        target = next(r for r in records if r["id"] == "dashboard_core_readback")
        target["readback"] = copy.deepcopy(governed.SEED_CONFIG)  # digest left as the patched config's
        result = self.pipeline(self.good(dashboard=records))
        self.assert_rejected(result, DASH, "readback digest does not bind")

    def test_request_and_response_digests_are_required(self):
        for key in ("request_sha256", "response_sha256", "readback_sha256"):
            with self.subTest(key=key):
                self.setUp()
                try:
                    records = ev.records(TYPED, core_version=self.core_version)
                    records[3][key] = "not-a-digest"
                    result = self.pipeline(self.good(typed=records))
                    self.assert_rejected(result, TYPED, key)
                finally:
                    self.tearDown()

    def test_typed_receipt_bound_to_another_core_fails(self):
        result = self.pipeline(self.good(typed=ev.records(TYPED, core_version="2000.1.0-other")))
        self.assert_rejected(result, TYPED, "disposable Core version")

    def test_typed_binding_must_name_the_lane_core_not_its_own_choice(self):
        # Records and binding agree with each other on another Core; the lane's Core decides.
        result = self.pipeline(ev.evidence(core_version="2000.1.0-other"))
        self.assert_rejected(result, TYPED, "disposable Core version")

    def test_typed_wrong_provider_contract_duplicate_or_extra_dispatch_fails(self):
        breaks = (
            ("provider", "upstream_read_gateway", "native Core control contract"),
            # HAMCP-638: the controls are native.  An ha-mcp control contract (the retired
            # 9.2.0 literals, the 8.5.0 one, and another tool's native contract) stays refused.
            ("provider_contract", "ha-mcp-9.2.0-single-power-v2", "native Core control contract"),
            ("provider_contract", "ha-mcp-8.5.0-single-power-v2", "native Core control contract"),
            ("provider_contract", governed.PROVIDER_CONTRACTS["9.2.0"]["control_fan"], "native Core control contract"),
            ("provider_attempt_count", 2, "single recorded attempt"),
            # A control that reached the ha-mcp peer is refused, whatever the count.
            ("upstream_dispatches", 1, "reached the ha-mcp peer"),
            ("upstream_dispatches", 2, "reached the ha-mcp peer"),
            ("duplicate_dispatches", 1, "duplicate request"),
            ("duplicate_same", False, "duplicate request"),
            ("arguments", {"entity_id": "light.other", "action": "turn_on"}, "public tool or arguments"),
        )
        for field, value, fragment in breaks:
            with self.subTest(field=field, value=value):
                self.setUp()
                try:
                    specs = ev.specs_for(TYPED, self.core_version)
                    specs["power_light_turn_on"]["facts"][field] = value
                    result = self.pipeline(self.good(typed=rebuild(TYPED, specs, self.core_version)))
                    self.assert_rejected(result, TYPED, fragment)
                finally:
                    self.tearDown()

    def test_typed_power_without_a_recorded_core_call_fails(self):
        # HAMCP-638: the one Core call_service is proven by Core's own counter.  A readback
        # that shows no new call is refused, and so is an expected state that drops the counter.
        for where in ("readback", "expected"):
            with self.subTest(where=where):
                self.setUp()
                try:
                    specs = ev.specs_for(TYPED, self.core_version)
                    spec = specs["power_light_turn_on"]
                    target = spec["readback"] if where == "readback" else spec["facts"]["expected"]
                    self.assertGreaterEqual(target["synthetic_service_calls"], 1)
                    target["synthetic_service_calls"] -= 1
                    result = self.pipeline(self.good(typed=rebuild(TYPED, specs, self.core_version)))
                    self.assert_rejected(result, TYPED, "readback mismatch")
                finally:
                    self.tearDown()

    def test_dashboard_plan_hash_must_bind_the_challenge(self):
        specs = ev.specs_for(DASH, self.core_version)
        specs["dashboard_approval_request"]["facts"]["bound_plan_hash"] = "d" * 64
        result = self.pipeline(self.good(dashboard=rebuild(DASH, specs, self.core_version)))
        self.assert_rejected(result, DASH, "exact plan hash")

    def test_approval_from_a_non_ingress_peer_fails(self):
        specs = ev.specs_for(DASH, self.core_version)
        specs["dashboard_ingress_approval"]["facts"]["peer"] = "127.0.0.1"
        result = self.pipeline(self.good(dashboard=rebuild(DASH, specs, self.core_version)))
        self.assert_rejected(result, DASH, "Supervisor Ingress peer")

    def test_peer_contact_a_missing_control_or_a_wrong_protocol_fails_both_cases(self):
        def log(**changes):
            return {"peer_log": {**ev.QUIET_PEER_LOG, **changes}}

        contact, control = "a request from Engineering", "control missing"
        unread = "peer request log was not observed"
        for changes, fragment in ((log(engineering_requests=1), contact),
                                  (log(engineering_posts=1), contact),
                                  (log(engineering_requests=2, engineering_posts=2), contact),
                                  (log(control_requests=0), control),
                                  (log(control_posts=0), control),
                                  (log(control_requests=0, control_posts=0), control),
                                  (log(control_requests=2), control),
                                  (log(control_posts=2), control),
                                  (log(engineering_requests=None), unread),
                                  (log(engineering_posts=False), unread),
                                  (log(control_requests=True), unread),
                                  ({"peer_log": {"forwarded": 40, "peer_posts": 40}}, unread),
                                  ({"protocols": ["2025-06-18"]}, "2025-03-26"),
                                  ({"protocols": [ev.PROTOCOL, ev.PROTOCOL]}, "2025-03-26"),
                                  ({"protocols": []}, "2025-03-26")):
            with self.subTest(changes=changes):
                self.setUp()
                try:
                    result = self.pipeline(self.good(**changes))
                    for case in governed.CASES:
                        self.assert_rejected(result, case, fragment)
                finally:
                    self.tearDown()

    def test_lane_failure_after_full_evidence_still_fails(self):
        cases = self.base / "cases"
        code = self.command(self.good(), cases, raise_exc=governed.LaneFailure("peer_package_version_mismatch"))
        self.assertEqual(code, 1)
        for case in governed.CASES:
            value = json.loads((cases / f"{case}.json").read_text())
            self.assertEqual(value["status"], "failed")
            self.assertIn("peer_package_version_mismatch", value["reason"])

    def test_unexpected_exception_reports_only_its_category(self):
        cases = self.base / "cases"
        code = self.command(self.good(), cases, raise_exc=RuntimeError("synthetic-secret-token"))
        self.assertEqual(code, 1)
        for case in governed.CASES:
            text = (cases / f"{case}.json").read_text()
            self.assertNotIn("synthetic-secret-token", text)
            self.assertIn("lane error: RuntimeError", json.loads(text)["reason"])

    def test_never_writes_skipped_and_always_writes_both_cases(self):
        cases = self.base / "cases"
        self.command({}, cases)
        for case in governed.CASES:
            value = json.loads((cases / f"{case}.json").read_text())
            self.assertEqual(value["status"], "failed")
            self.assertEqual(value["endpoint_form"], "strict_full")

    def test_engineering_image_must_be_the_lane_image(self):
        with self.assertRaises(SystemExit), redirect_stdout(io.StringIO()), \
                unittest.mock.patch("sys.stderr", io.StringIO()):
            self.command(self.good(), self.base / "cases", argv_extra=("--engineering-image", "ghcr.io/x:latest"))
        with self.assertRaises(governed.LaneFailure):
            plan = governed.Plan("amd64", {}, {}, "ghcr.io/x:latest", "1", self.base, "governed91-1-amd64")
            governed.engineering_command(plan, governed.STAGES[0], self.base, self.base / "env")

    def test_ci_job_gate(self):
        cases = self.base / "cases"
        with redirect_stdout(io.StringIO()):
            code = governed.main(["--peers", json.dumps(self.row()["peers"]), "--architecture", "amd64",
                                  "--cases-dir", str(cases), "--configuration", "91_only",
                                  "--expected-engineering-version", "1"],
                                 runner=self.runner(self.good()),
                                 environ={"GITHUB_ACTIONS": "true", "GITHUB_JOB": "other"})
        self.assertEqual(code, 1)
        self.assertIn("not_exact_image_admission_lanes_job",
                      json.loads((cases / f"{DASH}.json").read_text())["reason"])


class ForgeryTests(Harness):
    """A ``passed`` case file or manifest that does not carry the evidence is refused."""

    def test_forged_passed_case_file_is_flipped_by_the_manifest_writer(self):
        forgeries = {
            "no operations": lambda o: o.update(operations=[]),
            "unverified record": lambda o: o["operations"][2]["facts"].update(success=False),
            "no peer log": lambda o: o.update(peer_log={}),
        }
        for label, forge_observed in forgeries.items():
            with self.subTest(forgery=label):
                self.setUp()
                try:
                    def forge(cases):
                        for case in governed.CASES:
                            path = cases / f"{case}.json"
                            value = json.loads(path.read_text())
                            forge_observed(value["observed"])
                            value.update(status="passed", reason="")
                            path.write_text(json.dumps(value))
                    result = self.pipeline(self.good(), forge=forge)
                    for case in governed.CASES:
                        entry = next(c for c in result["manifest"]["cases"] if c["name"] == case)
                        self.assertEqual(entry["status"], "failed")
                        self.assertTrue(entry["reason"].startswith("evidence: "), entry["reason"])
                    self.assertEqual(result["manifest"]["result"], "FAIL")
                    self.assertEqual(result["gate"]["acceptance"]["91_only"], "NOT ACCEPTED")
                finally:
                    self.tearDown()

    def test_forged_passed_case_with_failed_runner_verdict_is_flipped(self):
        def forge(cases):
            path = cases / f"{DASH}.json"
            value = json.loads(path.read_text())
            value.update(status="passed", reason="")
            path.write_text(json.dumps(value))
        breaks = omitted(DASH, "dashboard_peer_unused_for_write", self.core_version)
        result = self.pipeline(self.good(dashboard=breaks), forge=forge)
        self.assertEqual(result["cases"][DASH]["status"], "failed")
        entry = next(c for c in result["manifest"]["cases"] if c["name"] == DASH)
        self.assertEqual(entry["status"], "failed")
        self.assertIn("dashboard_peer_unused_for_write", entry["reason"])
        self.assertEqual(result["gate"]["acceptance"]["91_only"], "NOT ACCEPTED")

    def forged_gate(self, mutate) -> tuple[dict, list[str]]:
        result = self.pipeline(self.good())
        manifests = [json.loads(p.read_text()) for p in sorted((self.base / "manifests").glob("*.json"))]
        for manifest in manifests:
            if manifest["configuration"] == "91_only":
                for case in manifest["cases"]:
                    if case["name"] in governed.REQUIRED_OPERATIONS:
                        mutate(case)
        self.assertEqual(result["gate"]["acceptance"]["91_only"], "ACCEPTED")
        return lanes.verify_manifests(manifests, self.matrix, COMMIT)

    def test_forged_manifest_without_operation_evidence_is_not_accepted(self):
        forgeries = {
            "operations removed": lambda c: c.pop("operations"),
            "operation dropped": lambda c: c["operations"].pop(),
            "operation duplicated": lambda c: c["operations"].append(dict(c["operations"][0])),
            "verified false": lambda c: c["operations"][0].update(verified=False),
            "verified string": lambda c: c["operations"][0].update(verified="true"),
            "digest malformed": lambda c: c["operations"][0].update(readback_sha256="0" * 63),
            "extra field": lambda c: c["operations"][0].update(note="trust me"),
        }
        for label, mutate in forgeries.items():
            with self.subTest(forgery=label):
                self.setUp()
                try:
                    acceptance, errors = self.forged_gate(mutate)
                    self.assertEqual(acceptance["91_only"], "NOT ACCEPTED")
                    self.assertTrue(any("governed evidence" in e for e in errors), errors)
                finally:
                    self.tearDown()

    def test_manifest_verified_flag_is_recomputed_not_copied(self):
        records = ev.records(TYPED, core_version=self.core_version)
        records[0]["verified"] = True
        records[0]["facts"]["success"] = False
        compact = governed.compact_operations(TYPED, {"operations": records,
                                                      "binding": ev.binding_for(TYPED, self.core_version),
                                                      "core_version": self.core_version})
        self.assertFalse(compact[0]["verified"])


class ProxyLogTests(unittest.TestCase):
    def test_guide_receipt_and_setter_key_are_recorded_only_as_digests(self):
        receipt = ev.RECEIPT
        body = json.dumps({"jsonrpc": "2.0", "id": 3, "result": {"content": [
            {"type": "text", "text": "guide ... " + receipt}]}}).encode()
        guide = governed.log_entry({"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {
            "name": governed.GUIDE_TOOL, "arguments": dict(governed.GUIDE_ARGUMENTS)}}, 200, "application/json", body)
        self.assertEqual(guide["receipt_sha256"], [hashlib.sha256(receipt.encode()).hexdigest()])
        self.assertEqual(guide["arguments"], governed.GUIDE_ARGUMENTS)
        self.assertNotIn(receipt, json.dumps(guide))
        setter = governed.log_entry({"jsonrpc": "2.0", "id": 4, "method": "tools/call", "params": {
            "name": governed.SETTER_TOOL, "arguments": {"url_path": "hamcp-governed", "config": {},
                                                         "config_hash": "0" * 16, "MandatoryBPS": False,
                                                         "return_screenshot": False,
                                                         "BestPracticeKey": receipt}}}, 200, "application/json", b"{}")
        self.assertEqual(setter["best_practice_key_sha256"], guide["receipt_sha256"][0])
        self.assertNotIn(receipt, json.dumps(setter))
        self.assertIsNotNone(governed.peer_unused_problem([guide, setter]))

    def test_initialize_protocol_is_read_from_sse(self):
        body = b'event: message\ndata: {"jsonrpc":"2.0","id":1,"result":{"protocolVersion":"2025-03-26"}}\n\n'
        entry = governed.log_entry({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}}, 200,
                                   "text/event-stream", body)
        self.assertEqual(entry["protocol"], "2025-03-26")

    def test_recording_proxy_forwards_and_logs_over_loopback(self):
        import threading
        from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
        import urllib.request

        class Peer(BaseHTTPRequestHandler):
            def log_message(self, *args):
                return

            def do_POST(self):
                self.rfile.read(int(self.headers.get("Content-Length") or 0))
                body = json.dumps({"jsonrpc": "2.0", "id": 1, "result": {"content": [
                    {"type": "text", "text": ev.RECEIPT}]}}).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

        peer = ThreadingHTTPServer(("127.0.0.1", 0), Peer)
        threading.Thread(target=peer.serve_forever, daemon=True).start()
        proxy = governed.RecordingProxy(0, peer.server_address[1])
        proxy.start()
        try:
            port = proxy.server.server_address[1]
            payload = json.dumps({"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {
                "name": governed.GUIDE_TOOL, "arguments": dict(governed.GUIDE_ARGUMENTS)}}).encode()
            request = urllib.request.Request(f"http://127.0.0.1:{port}{governed.SECRET_PATH}", data=payload,
                                             method="POST",
                                             headers={"Content-Type": "application/json"})
            with urllib.request.urlopen(request, timeout=10) as response:  # noqa: S310 - loopback
                self.assertIn(ev.RECEIPT, response.read().decode())
            self.assertEqual((proxy.received, proxy.forwarded), (1, 1))
            self.assertEqual(governed.calls(proxy.since(0), governed.GUIDE_TOOL), 1)
            self.assertEqual(proxy.since(0)[0]["receipt_sha256"], [ev.RECEIPT_SHA256])
        finally:
            proxy.stop()
            peer.shutdown()
            peer.server_close()

    def test_recording_proxy_refuses_a_path_off_the_harness_routes_without_forwarding(self):
        import threading
        from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
        import urllib.error
        import urllib.request

        reached = []

        class Peer(BaseHTTPRequestHandler):
            def log_message(self, *args):
                return

            def do_POST(self):
                reached.append(self.path)
                self.send_response(200)
                self.end_headers()

            do_GET = do_DELETE = do_POST

        peer = ThreadingHTTPServer(("127.0.0.1", 0), Peer)
        threading.Thread(target=peer.serve_forever, daemon=True).start()
        proxy = governed.RecordingProxy(0, peer.server_address[1])
        proxy.start()
        try:
            port = proxy.server.server_address[1]
            for method, path in (("POST", "/x"), ("GET", "/api/hassio/addons"),
                                 ("DELETE", governed.SECRET_PATH + "/../../api/config"),
                                 ("POST", governed.SECRET_PATH + "?token=synthetic")):
                request = urllib.request.Request(f"http://127.0.0.1:{port}{path}", data=b"{}" if method == "POST"
                                                 else None, method=method)
                with self.subTest(method=method, path=path):
                    with self.assertRaises(urllib.error.HTTPError) as caught:
                        urllib.request.urlopen(request, timeout=10)  # noqa: S310 - loopback
                    self.assertEqual(caught.exception.code, 502)
                    caught.exception.close()
            self.assertEqual(reached, [])
            self.assertEqual(proxy.forwarded, 0)
            # Refused, and still counted: Engineering asking for any path is a contact (HAMCP-897).
            self.assertEqual(proxy.received, 4)
            self.assertEqual(proxy.since(0), [])
        finally:
            proxy.stop()
            peer.shutdown()
            peer.server_close()


class PeerLogEvidenceTests(unittest.TestCase):
    """HAMCP-897: the real proxy, the real control request and a loopback peer with uvicorn's log lines."""

    def observe(self, *, before=(), direct=(), late=(), answers=True, polls=3):
        import threading
        import urllib.error
        from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
        import urllib.request
        lines = []

        class Peer(BaseHTTPRequestHandler):
            def log_message(self, *args):
                return

            def do_POST(self):
                self.rfile.read(int(self.headers.get("Content-Length") or 0))
                body = json.dumps({"jsonrpc": "2.0", "id": 1, "result": {"protocolVersion": ev.PROTOCOL}}).encode()
                if answers:
                    lines.append(f'INFO: 127.0.0.1:1 - "POST {self.path} HTTP/1.1" 200 OK')
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def do_GET(self):
                self.send_response(405)
                self.end_headers()

        peer = ThreadingHTTPServer(("127.0.0.1", 0), Peer)
        threading.Thread(target=peer.serve_forever, daemon=True).start()
        proxy = governed.RecordingProxy(0, peer.server_address[1])
        proxy.start()
        port = proxy.server.server_address[1]
        lane = SimpleNamespace(proxy=proxy, peer_container="synthetic-peer")
        docker = lambda *_a, **_k: SimpleNamespace(stdout="", stderr="\n".join(lines))  # noqa: E731
        post_initialize = governed.post_initialize

        def send(requests, to):
            for method, path in requests:
                request = urllib.request.Request(f"http://127.0.0.1:{to}{path}", method=method,
                                                 data=b"{}" if method == "POST" else None)
                try:
                    urllib.request.urlopen(request, timeout=10).close()  # noqa: S310 - loopback
                except urllib.error.HTTPError as error:
                    error.close()

        def control(url):
            send(late, port)
            return post_initialize(url)

        try:
            send(before, port)
            send(direct, peer.server_address[1])
            with unittest.mock.patch.object(governed, "PROXY_PORT", port), \
                    unittest.mock.patch.object(governed, "CONTROL_LOG_POLLS", polls), \
                    unittest.mock.patch.object(governed, "post_initialize", control), \
                    unittest.mock.patch.object(governed, "docker", docker):
                return asyncio.run(governed.peer_log_evidence(lane, governed.STAGES[0], 0, 0))
        finally:
            proxy.stop()
            peer.shutdown()
            peer.server_close()

    def test_a_silent_stage_and_a_working_log_pass(self):
        log, protocols = self.observe()
        self.assertEqual((log, protocols), (ev.QUIET_PEER_LOG, [ev.PROTOCOL]))
        self.assertIsNone(governed.peer_log_problem(log))

    def test_every_kind_of_request_during_the_stage_is_seen(self):
        for method, path in (("POST", governed.STRICT_PATH), ("GET", governed.STRICT_PATH), ("POST", "/other")):
            with self.subTest(method=method, path=path):
                log, _ = self.observe(before=((method, path),))
                self.assertEqual(log["engineering_requests"], 1)
                self.assertIn("a request from Engineering", governed.peer_log_problem(log))

    def test_a_request_that_goes_around_the_proxy_is_seen_in_the_peer_log(self):
        log, _ = self.observe(direct=(("POST", governed.STRICT_PATH),))
        self.assertEqual((log["engineering_requests"], log["engineering_posts"]), (0, 1))
        self.assertIn("a request from Engineering", governed.peer_log_problem(log))

    def test_a_late_request_beside_the_control_is_refused(self):
        log, _ = self.observe(late=(("GET", governed.STRICT_PATH),))
        self.assertEqual((log["control_requests"], log["control_posts"]), (2, 1))
        self.assertIn("control missing", governed.peer_log_problem(log))

    def test_a_peer_log_without_the_control_line_is_refused(self):
        log, _ = self.observe(answers=False)
        self.assertEqual(log["control_posts"], 0)
        self.assertIn("control missing", governed.peer_log_problem(log))


class WorkflowStepTests(unittest.TestCase):
    """The governed runner is a bounded 91_only step in the lanes job; nothing else changes."""

    @classmethod
    def setUpClass(cls):
        import yaml
        cls.job = yaml.safe_load((ROOT / ".github/workflows/ci.yml").read_text(encoding="utf-8"))[
            "jobs"]["exact-image-admission-lanes"]

    def step(self, prefix: str) -> dict:
        matches = [s for s in self.job["steps"] if str(s.get("name", "")).startswith(prefix)]
        self.assertEqual(len(matches), 1, prefix)
        return matches[0]

    def test_governed_step_runs_only_active_91_only_with_the_lane_image(self):
        step = self.step("Cases governed dashboard and public typed controls")
        self.assertEqual(step["if"], "${{ !cancelled() && matrix.state == 'active' && "
                                     "matrix.configuration == '91_only' }}")
        self.assertEqual(step["timeout-minutes"], 20)
        self.assertNotIn("uses", step)
        self.assertNotIn("env", step)
        self.assertNotIn("continue-on-error", step)
        run = step["run"]
        self.assertIn("scripts/exact_image_admission_91_governed.py", run)
        self.assertIn("--engineering-image engineering-admission-lane:test", run)
        self.assertNotIn("|| true", run)
        self.assertNotIn("secrets.", run)

    def test_cleanup_removes_every_governed_container_network_and_work_dir(self):
        run = self.step("Remove disposable exact-image admission environment")["run"]
        self.assertIn("docker ps -aq --filter label=io.hass-mcp.governed91", run)
        self.assertIn("docker network ls -q --filter label=io.hass-mcp.governed91", run)
        self.assertIn('"$RUNNER_TEMP/governed91"', run)
        self.assertEqual(governed.LABEL, "io.hass-mcp.governed91")

    def test_misleading_parity_promotion_is_retired(self):
        text = (ROOT / ".github/workflows/ci.yml").read_text(encoding="utf-8")
        self.assertNotIn("91_parity_dashboard_gateway_acceptance", text)
        self.assertNotIn("dashboard gateway acceptance", text)
        self.assertNotIn("91_parity_dashboard_gateway_acceptance", lanes.case_names("91_only"))

    def test_retired_side_by_side_stages_have_no_step(self):
        # HAMCP-437: the side_by_side stages retired with the beta.7 in-place rollback (HAMCP-405).
        text = (ROOT / ".github/workflows/ci.yml").read_text(encoding="utf-8")
        for fragment in ("side_by_side", "side-by-side", "--rollback-identity", "beta.7 rollback"):
            self.assertNotIn(fragment, text)


STAGE = {s.key: s for s in governed.STAGES}
OTHER_IMAGE = "ghcr.io/example/engineering@sha256:" + "0" * 64


class StageIdentityTests(Harness):
    """The 91_only stage runs the lane-built image at the expected version against the strict 9.2.0 peer."""

    def identity_break(self, mutate) -> dict:
        return self.pipeline(self.good(identities={"91_only": mutate(ev.identity_for(STAGE["91_only"]))}))

    def test_stage_table_is_the_strict_9_2_0_stage_only(self):
        self.assertEqual([s.key for s in governed.STAGES], ["91_only"])
        self.assertEqual(governed.CONFIGURATIONS, ("91_only",))
        stage = STAGE["91_only"]
        self.assertEqual((stage.configuration, stage.upstream_version, stage.endpoint_form),
                         ("91_only", "9.2.0", "strict_full"))
        self.assertEqual(stage.cases, (DASH, TYPED))
        self.assertEqual(set(governed.REQUIRED_OPERATIONS), set(governed.ALL_CASES))
        plan = governed.Plan("amd64", {}, {}, governed.LANE_IMAGE, "x", self.base, "governed91-1-amd64")
        self.assertEqual(governed.stage_image(plan, stage), governed.LANE_IMAGE)
        with self.assertRaises(governed.LaneFailure):
            governed.stage_image(governed.Plan("amd64", {}, {}, OTHER_IMAGE, "x", self.base,
                                               "governed91-1-amd64"), stage)

    def test_91_only_identity_must_name_the_strict_9_1_stage(self):
        for label, mutate, fragment in (
                ("missing", lambda i: None, "stage identity was not recorded"),
                ("other stage", lambda i: dict(i, key="stage_a"), "evidence belongs to another stage"),
                ("legacy endpoint", lambda i: dict(i, endpoint_path=governed.SECRET_PATH), "strict_full value"),
                ("8.5 peer", lambda i: dict(i, upstream_version="8.5.0"), "stage peer is not ha-mcp 9.2.0"),
                ("other architecture", lambda i: dict(i, architecture="arm64"), "stage architecture"),
                ("other image", lambda i: dict(i, engineering_image=OTHER_IMAGE), "lane-built"),
                ("other version", lambda i: dict(i, engineering_version="2.4.2-beta.5"),
                 "not the lane build's expected version"),
                ("no version", lambda i: {k: v for k, v in i.items() if k != "engineering_version"},
                 "not the lane build's expected version")):
            with self.subTest(case=label):
                self.setUp()
                try:
                    result = self.identity_break(mutate)
                    for case in governed.CASES:
                        self.assert_rejected(result, case, fragment)
                finally:
                    self.tearDown()

    def test_a_stage_failure_fails_both_cases(self):
        evidence = self.good()
        evidence["stages"]["91_only"]["failure"] = "engineering_version_mismatch"
        result = self.pipeline(evidence)
        for case in governed.CASES:
            self.assert_rejected(result, case, "stage refused: engineering_version_mismatch")

    def test_retired_configuration_is_refused(self):
        self.assertNotIn("side_by_side", governed.STAGES_BY_CONFIGURATION)
        cases = self.base / "cases"
        cases.mkdir()
        row = self.row()
        argv = ["--peers", json.dumps(row["peers"]), "--architecture", "amd64", "--cases-dir", str(cases),
                "--configuration", "side_by_side", "--expected-engineering-version", ev.ENGINEERING_VERSION,
                "--work-dir", str(self.base / "work")]
        with redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            try:
                code = governed.main(argv, runner=self.runner(self.good()), environ={})
            except SystemExit as exit_:
                code = exit_.code
        self.assertNotEqual(code, 0)
        self.assertEqual([p.name for p in cases.glob("*.json") if json.loads(p.read_text())["status"] == "passed"],
                         [])


class PeerSourceBindingTests(unittest.TestCase):
    def test_peer_selection_is_the_reviewed_9_2_0_row(self):
        sw = support_window()
        matrix = sw.strict_full_matrix(sw.load(ROOT), "pr", registry_matrix())
        typed = __import__("exact_image_admission_91_typed")
        row = next(r for r in matrix["include"] if r["configuration"] == "91_only")
        peer = governed.select_peer(row["peers"], "91_only", "amd64", typed.reviewed_release)
        self.assertEqual((peer["role"], peer["version"]), ("candidate", "9.2.0"))
        self.assertEqual(peer["image"], row["peers"]["candidate"]["upstream_image"])
        with self.assertRaises(governed.LaneFailure):
            bad = copy.deepcopy(row["peers"])
            bad["candidate"]["image_index_digest"] = "sha256:" + "0" * 64
            governed.select_peer(bad, "91_only", "amd64", typed.reviewed_release)
        with self.assertRaises(governed.LaneFailure):
            bad = copy.deepcopy(row["peers"])
            bad["candidate"]["upstream_version"] = "8.5.0"
            governed.select_peer(bad, "91_only", "amd64", typed.reviewed_release)

    def test_version_bound_guide_reads_and_contracts_equal_the_runtime_source(self):
        from ha_mcp_engineering.clients import mcp as client
        from ha_mcp_engineering.fan.contracts import FAN_NATIVE_CONTRACT
        from ha_mcp_engineering.helper_value.contracts import HELPER_NATIVE_CONTRACT
        from ha_mcp_engineering.power.contracts import POWER_NATIVE_CONTRACT
        self.assertEqual(set(governed.GUIDE_ARGUMENTS_BY_VERSION), {"9.2.0"})
        self.assertEqual(governed.GUIDE_ARGUMENTS_BY_VERSION["9.2.0"],
                         {"file": "references/dashboard-guide.md"})
        self.assertFalse(hasattr(client, "_BEST_PRACTICES_ARGUMENT_REWRITES"))  # HAMCP-641
        self.assertEqual(set(governed.PROVIDER_CONTRACTS), {"9.2.0"})
        self.assertEqual(governed.PROVIDER_CONTRACTS["9.2.0"], {
            "control_power": POWER_NATIVE_CONTRACT, "control_fan": FAN_NATIVE_CONTRACT,
            "control_helper": HELPER_NATIVE_CONTRACT})

    def test_peer_access_log_pattern_matches_only_the_stage_endpoint(self):
        legacy = governed.peer_post_pattern(governed.SECRET_PATH)
        strict = governed.peer_post_pattern(governed.STRICT_PATH)
        line = '"POST {} HTTP/1.1" 200'
        self.assertTrue(legacy.search(line.format(governed.SECRET_PATH)))
        self.assertTrue(legacy.search(line.format(governed.SECRET_PATH + "/")))
        self.assertFalse(legacy.search(line.format(governed.STRICT_PATH)))
        self.assertTrue(strict.search(line.format(governed.STRICT_PATH)))
        self.assertFalse(strict.search(line.format(governed.SECRET_PATH)))


import asyncio  # noqa: E402
import contextlib  # noqa: E402
from types import SimpleNamespace  # noqa: E402
import unittest.mock  # noqa: E402  (used by test_engineering_image_must_be_the_lane_image)

import mcp  # noqa: E402  (run_stage imports ClientSession / streamablehttp_client at call time)
import mcp.client.streamable_http as mcp_transport  # noqa: E402

# --------------------------------------------------------------------------
# F2 residual (#407 combined review, comment 6725224530): an errored public MCP
# envelope must never become verified governed evidence. These tests drive the
# ACTUAL dashboard_flow / typed_flow and mcp_call against a bounded synthetic
# MCP session (as Codex's pr407-combined-*-probes.py do), then the real
# command -> case file -> manifest -> gate pipeline.
# --------------------------------------------------------------------------

NINETY_ONE_STAGE = governed.STAGES[0]


async def _no_sleep(_seconds):
    return None


class FakeProxy:
    def __init__(self):
        self.entries = []

    def mark(self):
        return len(self.entries)

    def since(self, mark):
        return self.entries[mark:]


def mcp_result(payload: dict, is_error: bool):
    return SimpleNamespace(content=[SimpleNamespace(text=json.dumps(payload))], isError=is_error)


# F2 residual B (#407 Delta 3 review, comment 6727880633): the application error fields that
# ``exact_image_admission_91_runners.health_problem`` already refuses (HEALTH_ERROR_FIELDS).
CONTRADICTORY_FIELDS = ("error_code", "error", "errors")


def errored_result(data: dict, code: str, envelope: str = "mcp_error"):
    """An errored response that still carries plausible ``data``.

    ``mcp_error``: MCP ``isError`` with ``success: false`` and an error code.
    A field of CONTRADICTORY_FIELDS: a contradictory envelope -- ``success:
    true``, ``isError: false`` -- that nonetheless carries that nonempty
    application error field.
    """

    if envelope == "mcp_error":
        return mcp_result({"success": False, "data": data, "error_code": code}, True)
    value = {"error_code": code, "error": f"synthetic {code}", "errors": [{"code": code}]}[envelope]
    return mcp_result({"success": True, "data": data, envelope: value}, False)


class FakeDashboardSession:
    """Synthetic Engineering MCP for the governed dashboard flow.

    ``bad`` names which reads return an MCP error (isError=true, success=false,
    an error code) alongside plausible data: ``task`` (final task read),
    ``config`` (final config read), ``both``, ``plan_status`` (every
    get_change_plan), ``refused_plan_status`` (only the read after the refused
    apply), ``list``, ``seed_config`` (first config read), ``poll`` (the task
    poll after an accepted apply). ``accepted`` makes apply return
    ``accepted`` so the flow polls get_execution_task. ``envelope`` selects
    how an errored read looks (see ``errored_result``).
    """

    def __init__(self, proxy, stage, bad="none", accepted=False, envelope="mcp_error", events=None,
                 save_fault=None, relay=None):
        self.proxy, self.stage, self.bad, self.accepted, self.envelope = proxy, stage, bad, accepted, envelope
        self.relay = relay
        # ``events`` is the synthetic Core feed; each approved apply makes the native save Core would fire.
        # ``save_fault``: unauthorized (a save during the refused apply), between (a save between the refused
        # and the approved apply), duplicate (two saves), other (also a save to another dashboard), missing,
        # approval_no_apply (one save during the approval request and NONE during the approved apply).
        # ``rejected_*``: Core REJECTS the save command (config_not_found), so it fires no lovelace_updated
        # event and only the relay sees it: rejected_unauthorized (during the refused apply), rejected_extra
        # (beside the one successful apply), rejected_other (a rejected save to another dashboard).
        self.events, self.save_fault = events, save_fault
        self.state, self.gets, self.applies, self.plan_reads, self.task_reads = "awaiting_approval", 0, 0, 0, 0
        self.errors = []

    def save(self, url_path, rejected=False):
        """One native save as the transport sees it: the command always, Core's event only if Core accepted."""

        if self.relay is not None:
            self.relay.emit_command(url_path)
        if not rejected:
            self.events.emit_save(url_path)

    async def call_tool(self, name, args):
        err = False
        if name == "list_dashboards":
            data = {"dashboards": [{"url_path": governed.DASHBOARD_URL_PATH}]}
            err = self.bad == "list"
        elif name == "get_dashboard_config":
            self.gets += 1
            if self.gets > 1 and self.save_fault == "rejected_verify_config":
                self.save(governed.DASHBOARD_URL_PATH, rejected=True)
            data = {"configuration": governed.SEED_CONFIG if self.gets == 1 else governed.PATCHED_CONFIG,
                    "config_hash": "0" * 16}
            err = (self.gets == 1 and self.bad == "seed_config") or (self.gets > 1 and self.bad in ("config", "both"))
        elif name == "create_dashboard_update_plan":
            if self.save_fault == "rejected_planning":
                self.save(governed.DASHBOARD_URL_PATH, rejected=True)
            if self.save_fault == "planning":
                self.save(governed.DASHBOARD_URL_PATH)
            data = {"plan_id": ev.PLAN_ID, "plan_hash": ev.PLAN_HASH, "status": "awaiting_approval"}
        elif name == "get_change_plan":
            self.plan_reads += 1
            data = {"status": self.state}
            err = self.bad == "plan_status" or (self.bad == "refused_plan_status" and self.plan_reads == 2)
        elif name == "approve_change_plan":
            if self.save_fault in ("between", "approval_no_apply"):
                self.save(governed.DASHBOARD_URL_PATH)
            data = {"status": "approval_pending", "approval_action": "plan_approval", "challenge_id": "synthetic",
                    "bound_plan_hash": ev.PLAN_HASH}
        elif name == "apply_change_plan":
            self.applies += 1
            if self.applies == 1:
                if self.save_fault == "unauthorized":
                    self.save(governed.DASHBOARD_URL_PATH)
                if self.save_fault == "rejected_unauthorized":
                    self.save(governed.DASHBOARD_URL_PATH, rejected=True)
                return mcp_result({"success": False, "error_code": "approval_required"}, False)
            if self.events is not None and self.save_fault not in ("missing", "approval_no_apply"):
                for _ in range(2 if self.save_fault == "duplicate" else 1):
                    self.save(governed.DASHBOARD_URL_PATH)
                if self.save_fault == "other":
                    self.save("energy")
                if self.save_fault == "rejected_extra":
                    self.save(governed.DASHBOARD_URL_PATH, rejected=True)
                if self.save_fault == "rejected_other":
                    self.save("energy", rejected=True)
            data = {"status": "accepted", "task_id": ev.TASK_ID, "provider_dispatch_occurred": True,
                    "redispatch_performed": False} if self.accepted else \
                {"status": "applied", "task_state": "succeeded_verified", "provider_dispatch_occurred": True,
                 "redispatch_performed": False, "task_id": ev.TASK_ID}
        elif name == "get_execution_task":
            self.task_reads += 1
            data = {"state": "succeeded_verified", "terminal": True}
            polled = self.accepted and self.task_reads == 1
            if not polled and self.save_fault == "rejected_verify_task":
                self.save(governed.DASHBOARD_URL_PATH, rejected=True)
            err = (self.bad == "poll" and polled) or (not polled and self.bad in ("task", "both"))
        else:
            raise AssertionError(name)
        if err:
            self.errors.append(name)
            return errored_result(data, "synthetic_read_failure", self.envelope)
        return mcp_result({"success": True, "data": data}, False)


class FakeCoreSocket:
    """The lane's direct Core socket; ``during`` runs inside the Core readback (a save sent while it is read)."""

    def __init__(self, during=None):
        self.during = during

    async def command(self, request):
        if self.during is not None:
            self.during()
        return copy.deepcopy(governed.PATCHED_CONFIG)


class FakeCoreRelay(governed.CoreRelay):
    """The recording relay without a socket: the fake session records the save commands the tap would read."""

    def __init__(self, live=True):
        super().__init__(0, 0)
        self.live = live

    @property
    def active(self):
        return self.live and not self.broken and not self.failed

    def emit_command(self, url_path):
        self.commands.append(url_path)


class FakeCoreEvents(governed.CoreEvents):
    """Core's call_service bus events without a websocket: the fake session emits real frame shapes."""

    def __init__(self, subscribed=True):
        super().__init__("ws://synthetic", "synthetic-token")
        self.subscribed = subscribed

    async def settle(self):
        return None

    def emit_save(self, url_path):
        """Core's own lovelace_updated event: one per lovelace/config/save (HAMCP-641 R3)."""

        self.ingest({"id": 2, "type": "event", "event": {"event_type": "lovelace_updated",
                                                           "data": {"url_path": url_path}}})

    def emit(self, domain, service, entity, *, listed=False):
        self.ingest({"id": 1, "type": "event", "event": {"event_type": "call_service", "data": {
            "domain": domain, "service": service,
            "service_data": {"entity_id": [entity] if listed else entity}}}})


class OrderedCoreEvents(FakeCoreEvents):
    """Records whether the earlier-stage events were drained (settled) before the case window was marked."""

    def __init__(self):
        super().__init__()
        self.calls = []

    async def settle(self):
        self.calls.append("settle")

    def mark_saves(self):
        self.calls.append("mark")
        return super().mark_saves()


class FakeTypedSession:
    """Synthetic Engineering MCP for the public typed flow.

    ``bad="duplicate"``: every duplicate public call returns an MCP error with
    the matching receipt. ``bad="poll"``: the first call returns a non-terminal
    receipt and the get_execution_task poll returns an MCP error carrying a
    plausible terminal receipt. ``polled`` alone makes the flow poll
    successfully (positive control). ``envelope`` selects how an errored
    response looks (see ``errored_result``).
    """

    def __init__(self, proxy, stage, core_version, bad="none", polled=False, envelope="mcp_error"):
        self.proxy, self.stage, self.core, self.bad, self.envelope = proxy, stage, core_version, bad, envelope
        self.polled = polled or bad == "poll"
        self.calls, self.current, self.counts, self.errors = {}, None, {}, []
        self.events, self.event_fault = None, None

    def emit_events(self, base, n):
        """HAMCP-638 R670-02: Core fires one call_service event per Core service call.

        ``event_fault=(domain, mode)`` breaks that domain: ``none`` (no event), ``two`` (a doubled
        Core call), ``duplicate`` (the replay reaches Core again).
        """
        domain, service = base["entity_id"].split(".")[0], base["action"]
        mode = self.event_fault[1] if self.event_fault and self.event_fault[0] == domain else "one"
        count = {"none": 0, "one": 1, "two": 2, "duplicate": 1}[mode] if n == 1 else (1 if mode == "duplicate" else 0)
        for _ in range(count):
            self.events.emit(domain, service, base["entity_id"])

    def receipt(self, name, terminal=True):
        receipt = {"task_id": ev.TASK_ID, "state": "succeeded_verified", "status": "succeeded_verified",
                   "terminal": True, "provider": governed.PROVIDERS[name],
                   "provider_contract": governed.PROVIDER_CONTRACTS[self.stage.upstream_version][name],
                   "provider_attempt_count": 1, "dispatch_intent_recorded": True,
                   "core_binding": {"version": self.core}}
        if not terminal:
            receipt.update(state="accepted", status="accepted", terminal=False)
        return receipt

    async def call_tool(self, name, args):
        if name == "get_execution_task":
            tool = governed.TYPED_TABLE[self.current][0]
            if self.bad == "poll":
                self.errors.append(name)
                return errored_result(self.receipt(tool), "synthetic_poll_failure", self.envelope)
            return mcp_result({"success": True, "data": self.receipt(tool)}, False)
        key = args["operation_id"]
        n = self.calls.get(key, 0) + 1
        self.calls[key] = n
        base = {k: v for k, v in args.items() if k != "operation_id"}
        self.current = next(k for k, v in governed.TYPED_TABLE.items() if v[0] == name and v[1] == base)
        if n == 1:
            # Native control (HAMCP-638): one Core call_service, nothing reaches the peer.
            self.counts[base["entity_id"]] = self.counts.get(base["entity_id"], 0) + 1
        if self.events is not None:
            self.emit_events(base, n)
        receipt = self.receipt(name, terminal=not (n == 1 and self.polled))
        if n > 1 and self.bad == "duplicate":
            self.errors.append(name)
            return errored_result(receipt, "synthetic_duplicate_failure", self.envelope)
        return mcp_result({"success": True, "data": receipt}, False)

    async def state(self, client, url, token, entity):
        if self.current is None:
            return {"state": "off", "attributes": {"synthetic_service_calls": 0}}
        tool, _base, expected = governed.TYPED_TABLE[self.current]
        state = {"state": expected["state"], "attributes": {k: v for k, v in expected.items() if k != "state"}}
        if tool == "control_power":
            state["attributes"]["synthetic_service_calls"] = self.counts[entity]
        return state


class FlowHarness(Harness):
    """Runs the ACTUAL dashboard_flow / typed_flow against a synthetic session, then the pipeline."""

    def flow_plan(self, stage, case):
        evidence = ev.evidence(stage.configuration, core_version=self.core_version)
        evidence[case] = {"operations": [], "binding": {}, "diagnostics": []}
        plan = governed.Plan("amd64", {}, {"version": self.core_version}, governed.LANE_IMAGE,
                             ev.ENGINEERING_VERSION, self.base / "work", "synthetic", evidence, stage.configuration)
        return plan, evidence

    def run_dashboard(self, stage, bad="none", accepted=False, envelope="mcp_error", save_fault=None,
                      events="live", relay="live", earlier=False):
        plan, evidence = self.flow_plan(stage, stage.dashboard_case)
        proxy = FakeProxy()
        feed = {"live": lambda: FakeCoreEvents(), "ordered": lambda: OrderedCoreEvents(), "unsubscribed": lambda: FakeCoreEvents(subscribed=False),
                "dead": self.dead_feed, "missing": lambda: None}[events]()
        # ``relay``: live, dead (stopped serving), broken (an unreadable stream), missing (no relay at all).
        carrier = None if relay == "missing" else FakeCoreRelay(live=relay != "dead")
        if relay == "broken":
            carrier.broken = True
        if earlier:  # an earlier stage already saved this dashboard: outside this case's window
            carrier.emit_command(governed.DASHBOARD_URL_PATH)
            feed.emit_save(governed.DASHBOARD_URL_PATH)
        session = FakeDashboardSession(proxy, stage, bad, accepted, envelope, feed or FakeCoreEvents(), save_fault,
                                       carrier)

        async def ingress(_plan_id):
            session.state = "approved"
            return {"rounds": [{"get_status": 200, "post_status": 200, "decision": "approved"}]}

        async def host_probe(_plan_id):
            return 403

        during = {"rejected_verify_core": lambda: session.save(governed.DASHBOARD_URL_PATH, rejected=True),
                  "rejected_other_verify_core": lambda: session.save("energy", rejected=True)}.get(save_fault)
        flow = governed.dashboard_flow(plan, stage, session, proxy, FakeCoreSocket(during), ingress, host_probe,
                                       feed, carrier)
        with unittest.mock.patch.object(governed.asyncio, "sleep", _no_sleep):
            asyncio.run(governed.guarded(plan, stage.dashboard_case, flow))
        return self.pipeline(evidence, configuration=stage.configuration), evidence, session

    @staticmethod
    def dead_feed():
        """A feed that was live and whose reader then died: fail closed, never read as zero saves."""

        feed = FakeCoreEvents()
        feed.failed = True
        return feed

    @staticmethod
    def stale_feed():
        """A feed holding a matching event from BEFORE the operation (an earlier or replayed call)."""

        feed = FakeCoreEvents()
        fan = governed.TYPED_TABLE["fan_turn_on"][1]
        feed.emit("fan", fan["action"], fan["entity_id"])
        return feed

    def run_typed(self, stage, bad="none", polled=False, envelope="mcp_error", event_fault=None, events="live"):
        plan, evidence = self.flow_plan(stage, stage.typed_case)
        proxy = FakeProxy()
        session = FakeTypedSession(proxy, stage, self.core_version, bad, polled, envelope)
        # "live" is a subscribed Core event feed, "unsubscribed" one that never subscribed, "missing" none at all.
        feed = {"live": lambda: FakeCoreEvents(), "ordered": lambda: OrderedCoreEvents(), "unsubscribed": lambda: FakeCoreEvents(subscribed=False),
                "stale": self.stale_feed, "missing": lambda: None}[events]()
        session.events, session.event_fault = feed, event_fault
        flow = governed.typed_flow(plan, stage, session, proxy, "http://127.0.0.1:1", "synthetic-token", feed)
        with unittest.mock.patch.object(governed, "core_state", session.state), \
                unittest.mock.patch.object(governed.asyncio, "sleep", _no_sleep):
            asyncio.run(governed.guarded(plan, stage.typed_case, flow))
        return self.pipeline(evidence, configuration=stage.configuration), evidence, session

    def assert_accepted(self, result, case):
        file = result["cases"][case]
        self.assertEqual(file["status"], "passed", file["reason"])
        self.assertEqual(len(file["observed"]["operations"]), 11)
        self.assertEqual(result["gate"]["acceptance"][result["configuration"]], "ACCEPTED")
        self.assertEqual(result["gate_code"], 0)

    def assert_failed_at(self, result, evidence, case, op, fragment="was not verified"):
        """The case failed, and ``op`` is the operation whose evidence the checker refused."""

        records = evidence[case]["operations"]
        self.assertEqual((records[-1]["id"], records[-1]["verified"]), (op, False))
        self.assert_rejected(result, case, "operation ")

    def assert_error_refused(self, result, evidence, session, case, op, flag, *, where="facts", fragment=""):
        self.assertTrue(session.errors, "the synthetic session injected no MCP error")
        # The flow stops at the failed operation, so the case names the first unexecuted one.
        self.assert_rejected(result, case, "operation ")
        observed = result["cases"][case]["observed"]
        self.assertIn({"failure": f"{op}_not_verified"}, observed["diagnostics"])
        record = next(r for r in evidence[case]["operations"] if r["id"] == op)
        self.assertFalse(record["verified"])
        # The failed envelope is carried in the stored record, so every re-derivation refuses it.
        self.assertIs((record[where] or {}).get(flag), False, record[where])
        stored = next(r for r in observed["operations"] if r["id"] == op)
        problem = governed.operation_problem(stored, governed.case_context(case, observed))
        self.assertIsNotNone(problem)
        self.assertIn(fragment, problem)
        entry = next(c for c in result["manifest"]["cases"] if c["name"] == case)
        compact = {o["id"]: o["verified"] for o in entry.get("operations") or []}
        self.assertIs(compact.get(op), False, compact)


class EnvelopeFlowTests(FlowHarness):
    """Codex's F2 demonstrations and positive controls on 91_only, through the real flows and pipeline.

    HAMCP-437: the beta.7 rollback-stage variants retired with that stage (HAMCP-405).
    """

    # -- Codex's dashboard demonstrations: {task, config, both, plan_status}
    def test_codex_dashboard_task_error_91_only_not_accepted(self):
        result, evidence, session = self.run_dashboard(NINETY_ONE_STAGE, "task")
        self.assert_error_refused(result, evidence, session, DASH, "dashboard_verify", "task_read_ok",
                                  fragment="error-free")

    def test_codex_dashboard_config_error_91_only_not_accepted(self):
        result, evidence, session = self.run_dashboard(NINETY_ONE_STAGE, "config")
        self.assert_error_refused(result, evidence, session, DASH, "dashboard_verify", "config_read_ok",
                                  fragment="error-free")

    def test_codex_dashboard_both_error_91_only_not_accepted(self):
        result, evidence, session = self.run_dashboard(NINETY_ONE_STAGE, "both")
        self.assert_error_refused(result, evidence, session, DASH, "dashboard_verify", "task_read_ok",
                                  fragment="error-free")

    def test_codex_dashboard_plan_status_error_91_only_not_accepted(self):
        result, evidence, session = self.run_dashboard(NINETY_ONE_STAGE, "plan_status")
        self.assert_error_refused(result, evidence, session, DASH, "dashboard_plan", "plan_read_ok",
                                  where="readback", fragment="get_change_plan")

    # -- HAMCP-641 R3: the lane counts native lovelace/config/save calls (Core's lovelace_updated events)
    def test_control_the_approved_apply_makes_exactly_one_native_save_and_the_refused_one_none(self):
        result, evidence, _session = self.run_dashboard(NINETY_ONE_STAGE)
        self.assert_accepted(result, DASH)
        records = {r["id"]: r["readback"] for r in evidence[DASH]["operations"]}
        refused = records["dashboard_apply_before_approval_refused"]
        self.assertEqual((refused["native_saves"], refused["native_saves_any"], refused["save_feed_live"]),
                         (0, 0, True))
        self.assertEqual((refused["native_save_commands"], refused["native_save_commands_any"],
                          refused["save_relay_live"]), (0, 0, True))
        applied = records["dashboard_apply"]
        self.assertEqual((applied["native_saves"], applied["native_saves_any"], applied["native_saves_since_plan"],
                          applied["save_feed_live"]), (1, 1, 1, True))
        self.assertEqual((applied["native_save_commands"], applied["native_save_commands_any"],
                          applied["native_save_commands_since_plan"], applied["save_relay_live"]), (1, 1, 1, True))

    def test_control_saves_an_earlier_stage_made_are_outside_the_case_window(self):
        result, evidence, _session = self.run_dashboard(NINETY_ONE_STAGE, earlier=True)
        self.assert_accepted(result, DASH)
        records = {r["id"]: r["readback"] for r in evidence[DASH]["operations"]}
        refused, applied = records["dashboard_apply_before_approval_refused"], records["dashboard_apply"]
        self.assertEqual((refused["native_saves_any"], refused["native_save_commands_any"]), (0, 0))
        self.assertEqual((applied["native_saves_since_plan"], applied["native_save_commands_since_plan"]), (1, 1))

    def test_an_unauthorized_native_save_before_approval_fails_the_case_and_the_manifest_gate(self):
        result, evidence, _session = self.run_dashboard(NINETY_ONE_STAGE, save_fault="unauthorized")
        self.assert_failed_at(result, evidence, DASH, "dashboard_apply_before_approval_refused")

    def test_a_native_save_between_the_refused_and_the_approved_apply_fails_the_case_and_the_gate(self):
        result, evidence, _session = self.run_dashboard(NINETY_ONE_STAGE, save_fault="between")
        self.assert_failed_at(result, evidence, DASH, "dashboard_apply")

    def test_a_duplicate_native_save_fails_the_case_and_the_manifest_gate(self):
        result, evidence, _session = self.run_dashboard(NINETY_ONE_STAGE, save_fault="duplicate")
        self.assert_failed_at(result, evidence, DASH, "dashboard_apply")

    def test_a_native_save_to_another_dashboard_fails_the_case_and_the_manifest_gate(self):
        result, evidence, _session = self.run_dashboard(NINETY_ONE_STAGE, save_fault="other")
        self.assert_failed_at(result, evidence, DASH, "dashboard_apply")

    def test_an_approved_apply_with_no_native_save_event_fails_the_case_and_the_manifest_gate(self):
        result, evidence, _session = self.run_dashboard(NINETY_ONE_STAGE, save_fault="missing")
        self.assert_failed_at(result, evidence, DASH, "dashboard_apply")

    def test_a_rejected_save_before_approval_fails_the_case_and_the_manifest_gate(self):
        # Core answers config_not_found and fires no lovelace_updated: only the relay saw the command.
        result, evidence, session = self.run_dashboard(NINETY_ONE_STAGE, save_fault="rejected_unauthorized")
        self.assert_failed_at(result, evidence, DASH, "dashboard_apply_before_approval_refused")
        refused = next(r for r in evidence[DASH]["operations"]
                       if r["id"] == "dashboard_apply_before_approval_refused")["readback"]
        self.assertEqual((refused["native_saves"], refused["native_saves_any"]), (0, 0))
        self.assertEqual((refused["native_save_commands"], refused["native_save_commands_any"]), (1, 1))
        self.assertEqual(result["gate_code"], 1)

    def test_a_rejected_extra_save_beside_one_successful_apply_fails_the_case_and_the_manifest_gate(self):
        result, evidence, _session = self.run_dashboard(NINETY_ONE_STAGE, save_fault="rejected_extra")
        self.assert_failed_at(result, evidence, DASH, "dashboard_apply")
        applied = evidence[DASH]["operations"][-1]["readback"]
        self.assertEqual((applied["native_saves"], applied["native_saves_any"]), (1, 1))
        self.assertEqual((applied["native_save_commands"], applied["native_save_commands_any"],
                          applied["native_save_commands_since_plan"]), (2, 2, 2))
        self.assertEqual(result["gate_code"], 1)

    def test_a_rejected_save_to_another_dashboard_fails_the_case_and_the_manifest_gate(self):
        result, evidence, _session = self.run_dashboard(NINETY_ONE_STAGE, save_fault="rejected_other")
        self.assert_failed_at(result, evidence, DASH, "dashboard_apply")
        applied = evidence[DASH]["operations"][-1]["readback"]
        self.assertEqual((applied["native_save_commands"], applied["native_save_commands_any"]), (1, 2))

    def test_a_rejected_save_during_planning_then_the_authorized_save_fails_the_case_and_the_manifest_gate(self):
        # Codex r3 probe 1: before the window moved, one rejected save sent while the plan was created fell
        # before the first mark, and the later authorized save made the apply read exactly one.
        result, evidence, _session = self.run_dashboard(NINETY_ONE_STAGE, save_fault="rejected_planning")
        self.assert_failed_at(result, evidence, DASH, "dashboard_plan")
        planned = evidence[DASH]["operations"][-1]["readback"]
        self.assertEqual((planned["native_saves_any"], planned["native_save_commands_any"]), (0, 1))
        self.assertEqual(result["gate_code"], 1)

    def test_an_accepted_save_during_planning_fails_the_case_and_the_manifest_gate(self):
        result, evidence, _session = self.run_dashboard(NINETY_ONE_STAGE, save_fault="planning")
        self.assert_failed_at(result, evidence, DASH, "dashboard_plan")
        self.assertEqual(result["gate_code"], 1)

    def test_an_authorized_save_then_a_rejected_extra_during_verification_fails_the_case_and_the_gate(self):
        # Codex r3 probe 2: the final count used to be taken before the task read and both readbacks.
        for fault, accepted in (("rejected_verify_task", False), ("rejected_verify_task", True),
                                ("rejected_verify_config", False), ("rejected_verify_core", False),
                                ("rejected_other_verify_core", False)):
            with self.subTest(fault=fault, accepted=accepted):
                self.setUp()
                result, evidence, _session = self.run_dashboard(NINETY_ONE_STAGE, save_fault=fault,
                                                                accepted=accepted)
                self.assert_failed_at(result, evidence, DASH, "dashboard_core_readback")
                applied = next(r for r in evidence[DASH]["operations"] if r["id"] == "dashboard_apply")["readback"]
                self.assertEqual((applied["native_saves_any"], applied["native_save_commands_any"]), (1, 1))
                final = evidence[DASH]["operations"][-1]["facts"]
                self.assertEqual((final["native_saves_any"], final["native_save_commands_any"]), (1, 2))
                self.assertEqual(result["gate_code"], 1)

    def test_a_save_during_approval_with_no_save_during_the_apply_fails_at_the_apply(self):
        # Codex r4 R3-M1: the whole-case window reads exactly one for this run (the save made during the
        # approval request), so only the dedicated apply window (0 events / 0 commands) shows the approved
        # apply sent no save.  The same single save before the apply plus the legitimate apply save is
        # ``test_a_native_save_between_the_refused_and_the_approved_apply_fails_the_case_and_the_gate``.
        for accepted in (False, True):
            with self.subTest(accepted=accepted):
                self.setUp()
                result, evidence, _session = self.run_dashboard(NINETY_ONE_STAGE, save_fault="approval_no_apply",
                                                                accepted=accepted)
                self.assert_failed_at(result, evidence, DASH, "dashboard_apply")
                applied = evidence[DASH]["operations"][-1]["readback"]
                self.assertEqual((applied["native_saves"], applied["native_saves_any"],
                                  applied["native_save_commands"], applied["native_save_commands_any"]),
                                 (0, 0, 0, 0))
                self.assertEqual((applied["native_saves_since_plan"], applied["native_save_commands_since_plan"]),
                                 (1, 1))
                self.assertEqual(result["gate_code"], 1)

    def test_the_case_window_opens_only_after_earlier_stage_events_are_drained(self):
        result, evidence, session = self.run_dashboard(NINETY_ONE_STAGE, events="ordered", earlier=True)
        self.assert_accepted(result, DASH)
        calls = session.events.calls
        self.assertEqual(calls[:2], ["settle", "mark"])

    def test_the_final_count_follows_the_core_readback_and_equals_the_one_approved_save(self):
        result, evidence, _session = self.run_dashboard(NINETY_ONE_STAGE)
        self.assert_accepted(result, DASH)
        operations = evidence[DASH]["operations"]
        self.assertEqual(operations[-1]["id"], "dashboard_core_readback")
        final = operations[-1]["facts"]
        self.assertEqual((final["native_saves"], final["native_saves_any"], final["native_save_commands"],
                          final["native_save_commands_any"]), (1, 1, 1, 1))
        planned = next(r for r in operations if r["id"] == "dashboard_plan")["readback"]
        self.assertEqual((planned["native_saves_any"], planned["native_save_commands_any"]), (0, 0))

    def test_a_final_count_that_is_missing_wrong_or_unobserved_fails_the_core_readback(self):
        good = dict(ev.FINAL_SAVES)
        self.assertIsNone(governed._native_save_problem(good, 1))
        for label, change in (("no count", {"native_save_commands_any": None}),
                              ("extra command", {"native_save_commands_any": 2}),
                              ("extra event", {"native_saves_any": 2}), ("zero", {"native_save_commands": 0}),
                              ("relay dead", {"save_relay_live": False}), ("feed dead", {"save_feed_live": False}),
                              ("bool", {"native_saves": True})):
            with self.subTest(label=label):
                self.assertIsNotNone(governed._native_save_problem(dict(good, **change), 1))

    def test_an_unobserved_relay_fails_closed_never_reads_as_zero_save_commands(self):
        for relay in ("dead", "broken", "missing"):
            with self.subTest(relay=relay):
                self.setUp()
                result, evidence, _session = self.run_dashboard(NINETY_ONE_STAGE, relay=relay)
                # The window opens before planning, so the first count-bearing operation is the plan.
                self.assert_failed_at(result, evidence, DASH, "dashboard_plan")
                planned = next(r for r in evidence[DASH]["operations"] if r["id"] == "dashboard_plan")["readback"]
                self.assertIsNone(planned["native_save_commands"])
                self.assertIs(planned["save_relay_live"], False)
                self.assertEqual(result["gate_code"], 1)

    def test_an_unobserved_save_window_fails_closed_never_reads_as_zero_saves(self):
        for events in ("unsubscribed", "dead", "missing"):
            with self.subTest(events=events):
                self.setUp()
                result, evidence, _session = self.run_dashboard(NINETY_ONE_STAGE, events=events)
                self.assert_failed_at(result, evidence, DASH, "dashboard_plan")
                planned = next(r for r in evidence[DASH]["operations"] if r["id"] == "dashboard_plan")
                self.assertIsNone(planned["readback"]["native_saves"])
                self.assertIs(planned["readback"]["save_feed_live"], False)

    # -- Codex's typed demonstration: duplicate_MCP_error
    def test_codex_typed_duplicate_error_91_only_not_accepted(self):
        result, evidence, session = self.run_typed(NINETY_ONE_STAGE, "duplicate")
        self.assert_error_refused(result, evidence, session, TYPED, governed.TYPED_OPERATIONS[0],
                                  "duplicate_read_ok", fragment="error-free")

    # -- Codex's positive controls: error-free envelopes stay ACCEPTED
    def test_control_dashboard_no_error_91_only_accepted(self):
        result, evidence, session = self.run_dashboard(NINETY_ONE_STAGE)
        self.assertEqual(session.errors, [])
        self.assert_accepted(result, DASH)
        # The deliberately refused pre-approval apply stays a failed envelope (negative control) ...
        refused = next(r for r in evidence[DASH]["operations"]
                       if r["id"] == "dashboard_apply_before_approval_refused")
        self.assertIs(refused["facts"]["success"], False)
        # ... while its plan-status readback came from an error-free read.
        self.assertIs(refused["readback"].get("plan_read_ok"), True)

    def test_control_typed_positive_91_only_accepted(self):
        result, _evidence, session = self.run_typed(NINETY_ONE_STAGE)
        self.assertEqual(session.errors, [])
        self.assert_accepted(result, TYPED)

    # -- Every other required public read, and every poll
    def test_dashboard_list_error_not_accepted(self):
        result, evidence, session = self.run_dashboard(NINETY_ONE_STAGE, "list")
        self.assert_error_refused(result, evidence, session, DASH, "dashboard_list", "success",
                                  fragment="list_dashboards did not succeed")

    def test_dashboard_seed_config_error_not_accepted(self):
        result, evidence, session = self.run_dashboard(NINETY_ONE_STAGE, "seed_config")
        self.assert_error_refused(result, evidence, session, DASH, "dashboard_get", "success",
                                  fragment="bound configuration")

    def test_refused_apply_plan_status_must_come_from_an_error_free_read(self):
        for stage in (NINETY_ONE_STAGE,):
            with self.subTest(stage=stage.key):
                self.setUp()
                try:
                    result, evidence, session = self.run_dashboard(stage, "refused_plan_status")
                    self.assertEqual(session.errors, ["get_change_plan"])
                    self.assert_error_refused(result, evidence, session, stage.dashboard_case,
                                              "dashboard_apply_before_approval_refused", "plan_read_ok",
                                              where="readback", fragment="refused apply")
                finally:
                    self.tearDown()

    def test_dashboard_poll_error_is_a_failure_not_retried_into_success(self):
        for stage in (NINETY_ONE_STAGE,):
            with self.subTest(stage=stage.key):
                self.setUp()
                try:
                    result, evidence, session = self.run_dashboard(stage, "poll", accepted=True)
                    self.assertEqual(session.errors, ["get_execution_task"])
                    self.assert_error_refused(result, evidence, session, stage.dashboard_case, "dashboard_apply",
                                              "poll_reads_ok", fragment="error-free")
                finally:
                    self.tearDown()

    def test_control_dashboard_successful_poll_accepted(self):
        result, evidence, session = self.run_dashboard(NINETY_ONE_STAGE, accepted=True)
        self.assertEqual((session.errors, session.task_reads), ([], 2))
        self.assert_accepted(result, DASH)
        apply = next(r for r in evidence[DASH]["operations"] if r["id"] == "dashboard_apply")
        self.assertIs(apply["facts"].get("poll_reads_ok"), True)

    def test_typed_poll_error_not_accepted(self):
        for stage in (NINETY_ONE_STAGE,):
            with self.subTest(stage=stage.key):
                self.setUp()
                try:
                    result, evidence, session = self.run_typed(stage, "poll")
                    self.assertEqual(session.errors, ["get_execution_task"])
                    self.assert_error_refused(result, evidence, session, stage.typed_case,
                                              governed.TYPED_OPERATIONS[0], "poll_reads_ok", fragment="error-free")
                finally:
                    self.tearDown()

    def test_control_typed_successful_poll_accepted(self):
        result, evidence, session = self.run_typed(NINETY_ONE_STAGE, polled=True)
        self.assertEqual(session.errors, [])
        self.assert_accepted(result, TYPED)
        self.assertTrue(all(r["facts"].get("poll_reads_ok") is True for r in evidence[TYPED]["operations"]))


class EnvelopeRecordTests(Harness):
    """A passing stored record whose envelope flag is flipped is refused by every re-derivation."""

    # (case, operation, location, flag, reason fragment)
    FLAGS = (
        (DASH, "dashboard_list", "facts", "success", "list_dashboards did not succeed"),
        (DASH, "dashboard_get", "facts", "success", "bound configuration"),
        (DASH, "dashboard_plan", "readback", "plan_read_ok", "get_change_plan"),
        (DASH, "dashboard_apply_before_approval_refused", "readback", "plan_read_ok", "refused apply"),
        (DASH, "dashboard_approval_request", "readback", "plan_read_ok", "before the Ingress decision"),
        (DASH, "dashboard_ingress_non_supervisor_refused", "readback", "plan_read_ok", "refused peer"),
        (DASH, "dashboard_ingress_approval", "readback", "plan_read_ok", "after the Ingress decision"),
        (DASH, "dashboard_apply", "facts", "poll_reads_ok", "error-free"),
        (DASH, "dashboard_verify", "facts", "task_read_ok", "error-free"),
        (DASH, "dashboard_verify", "facts", "config_read_ok", "error-free"),
        (TYPED, "power_light_turn_on", "facts", "success", "public typed call did not succeed"),
        (TYPED, "power_light_turn_on", "facts", "poll_reads_ok", "error-free"),
        (TYPED, "fan_turn_on", "facts", "duplicate_read_ok", "error-free"),
        (TYPED, "helper_input_select_select_option", "facts", "duplicate_read_ok", "error-free"),
    )

    def test_flipped_envelope_flag_in_a_forged_passed_case_is_refused_by_manifest_and_gate(self):
        for case, op, where, flag, fragment in self.FLAGS:
            with self.subTest(op=op, flag=flag):
                self.setUp()
                try:
                    def forge(cases, case=case, op=op, where=where, flag=flag):
                        path = cases / f"{case}.json"
                        value = json.loads(path.read_text())
                        record = next(r for r in value["observed"]["operations"] if r["id"] == op)
                        self.assertIs(record[where].get(flag), True)
                        record[where][flag] = False
                        # Keep every digest binding intact: only the envelope flag changed.
                        record["readback_sha256"] = governed.sha256(record["readback"])
                        record["verified"] = True
                        value.update(status="passed", reason="")
                        path.write_text(json.dumps(value))
                    result = self.pipeline(self.good(), forge=forge)
                    self.assertEqual(result["cases"][case]["status"], "passed")  # runner verdict before forgery
                    entry = next(c for c in result["manifest"]["cases"] if c["name"] == case)
                    self.assertEqual(entry["status"], "failed")
                    self.assertTrue(entry["reason"].startswith("evidence: "), entry["reason"])
                    self.assertIn(f"operation {op}:", entry["reason"])
                    self.assertIn(fragment, entry["reason"])
                    self.assertIs({o["id"]: o["verified"] for o in entry["operations"]}[op], False)
                    self.assertEqual(result["manifest"]["result"], "FAIL")
                    self.assertEqual(result["gate"]["acceptance"]["91_only"], "NOT ACCEPTED")
                    self.assertNotEqual(result["gate_code"], 0)
                finally:
                    self.tearDown()

    def test_missing_envelope_flag_is_refused(self):
        for case, op, where, flag, _fragment in self.FLAGS:
            with self.subTest(op=op, flag=flag):
                records = ev.records(case, core_version=self.core_version)
                record = next(r for r in records if r["id"] == op)
                self.assertIn(flag, record[where])
                record[where].pop(flag)
                record["readback_sha256"] = governed.sha256(record["readback"])
                context = governed.case_context(case, {"binding": ev.binding_for(case, self.core_version),
                                                       "core_version": self.core_version})
                self.assertIsNotNone(governed.operation_problem(record, context))
                compact = governed.compact_operations(case, {"operations": records,
                                                             "binding": ev.binding_for(case, self.core_version),
                                                             "core_version": self.core_version})
                self.assertIs({o["id"]: o["verified"] for o in compact}[op], False)

    def test_envelope_ok_requires_a_decoded_successful_non_error_envelope(self):
        envelope_ok = getattr(governed, "envelope_ok", None)
        self.assertIsNotNone(envelope_ok, "the runner has no envelope check")
        self.assertTrue(envelope_ok({"success": True, "data": {}}))
        for response in ({"success": False, "data": {}}, {"success": True, "mcp_is_error": True},
                         {"success": "true"}, {"data": {}}, {"success": False, "error_code": "undecodable_response"},
                         None, [], "success"):
            with self.subTest(response=response):
                self.assertFalse(envelope_ok(response))

        async def decode(text, is_error):
            async def call_tool(_name, _args):
                return SimpleNamespace(content=[SimpleNamespace(text=text)], isError=is_error)
            return (await governed.mcp_call(SimpleNamespace(call_tool=call_tool), "get_change_plan", {}))[1]
        self.assertTrue(envelope_ok(asyncio.run(decode('{"success": true, "data": {}}', False))))
        self.assertFalse(envelope_ok(asyncio.run(decode('{"success": true, "data": {}}', True))))
        self.assertFalse(envelope_ok(asyncio.run(decode("not json", False))))



# --------------------------------------------------------------------------
# F2 residuals (#407 Delta 3 review, comment 6727880633).
# B: a contradictory envelope -- success:true, isError:false, yet a nonempty
#    error_code / error / errors -- is not an error-free read (the rule
#    runners.health_problem already applies), on every read, poll and duplicate.
# A: the stage health read through the ACTUAL run_stages -> run_stage ->
#    mcp_call must be an error-free envelope before its version counts; a
#    failed one ends that stage through the existing stage-failure path.
# --------------------------------------------------------------------------

# (bad, operation, location, flag, reason fragment, accepted apply)
CONTRADICTORY_DASHBOARD = (
    ("task", "dashboard_verify", "facts", "task_read_ok", "error-free", False),
    ("config", "dashboard_verify", "facts", "config_read_ok", "error-free", False),
    ("both", "dashboard_verify", "facts", "task_read_ok", "error-free", False),
    ("plan_status", "dashboard_plan", "readback", "plan_read_ok", "get_change_plan", False),
    ("refused_plan_status", "dashboard_apply_before_approval_refused", "readback", "plan_read_ok",
     "refused apply", False),
    ("list", "dashboard_list", "facts", "success", "list_dashboards did not succeed", False),
    ("seed_config", "dashboard_get", "facts", "success", "bound configuration", False),
    ("poll", "dashboard_apply", "facts", "poll_reads_ok", "error-free", True),
)
CONTRADICTORY_TYPED = (
    ("duplicate", "duplicate_read_ok"),
    ("poll", "poll_reads_ok"),
)


class ContradictoryEnvelopeFlowTests(FlowHarness):
    """Residual B: every errored read as a contradictory success envelope, through the real flows."""

    def dashboard_variant(self, bad):
        _bad, op, where, flag, fragment, accepted = next(v for v in CONTRADICTORY_DASHBOARD if v[0] == bad)
        for stage in (NINETY_ONE_STAGE,):
            for field in CONTRADICTORY_FIELDS:
                with self.subTest(stage=stage.key, field=field):
                    self.setUp()
                    try:
                        result, evidence, session = self.run_dashboard(stage, bad, accepted, envelope=field)
                        self.assertTrue(session.errors)
                        self.assert_error_refused(result, evidence, session, stage.dashboard_case, op, flag,
                                                  where=where, fragment=fragment)
                    finally:
                        self.tearDown()

    def typed_variant(self, bad):
        flag = dict(CONTRADICTORY_TYPED)[bad]
        for stage in (NINETY_ONE_STAGE,):
            for field in CONTRADICTORY_FIELDS:
                with self.subTest(stage=stage.key, field=field):
                    self.setUp()
                    try:
                        result, evidence, session = self.run_typed(stage, bad, envelope=field)
                        self.assertTrue(session.errors)
                        self.assert_error_refused(result, evidence, session, stage.typed_case,
                                                  governed.TYPED_OPERATIONS[0], flag, fragment="error-free")
                    finally:
                        self.tearDown()

    # Codex's ten error-bearing variants: {task, config, both, plan_status} dashboard and the typed
    # duplicate, on 9.2.0, with every contradictory field.
    def test_contradictory_dashboard_task_read_not_accepted(self):
        self.dashboard_variant("task")

    def test_contradictory_dashboard_config_read_not_accepted(self):
        self.dashboard_variant("config")

    def test_contradictory_dashboard_task_and_config_reads_not_accepted(self):
        self.dashboard_variant("both")

    def test_contradictory_dashboard_plan_status_read_not_accepted(self):
        self.dashboard_variant("plan_status")

    def test_contradictory_typed_duplicate_not_accepted(self):
        self.typed_variant("duplicate")

    # Every other required read and both poll loops.
    def test_contradictory_refused_apply_plan_status_read_not_accepted(self):
        self.dashboard_variant("refused_plan_status")

    def test_contradictory_dashboard_list_not_accepted(self):
        self.dashboard_variant("list")

    def test_contradictory_dashboard_seed_config_read_not_accepted(self):
        self.dashboard_variant("seed_config")

    def test_contradictory_dashboard_poll_not_accepted(self):
        self.dashboard_variant("poll")

    def test_contradictory_typed_poll_not_accepted(self):
        self.typed_variant("poll")

    def test_empty_error_fields_on_a_successful_envelope_stay_accepted(self):
        # Control: present-but-empty error fields are not an error (the health_problem rule). Every
        # positive envelope the fakes serve carries them, through the real flows, and still verifies.
        self.assertTrue(governed.envelope_ok({"success": True, "data": {}, "error_code": None, "error": "",
                                              "errors": [], "mcp_is_error": False}))
        plain, served = mcp_result, []

        def with_empty_error_fields(payload, is_error):
            if payload.get("success") is True and not is_error:
                payload = {"error_code": None, "error": "", "errors": [], **payload}
                served.append(payload)
            return plain(payload, is_error)

        with unittest.mock.patch.object(sys.modules[__name__], "mcp_result", with_empty_error_fields):
            result, evidence, session = self.run_dashboard(NINETY_ONE_STAGE, accepted=True)
            self.assertEqual(session.errors, [])
            self.assert_accepted(result, NINETY_ONE_STAGE.dashboard_case)
            dashboard_served = len(served)
            self.assertGreater(dashboard_served, 0)
            self.setUp()
            result, evidence, session = self.run_typed(NINETY_ONE_STAGE, polled=True)
            self.assertEqual(session.errors, [])
            self.assert_accepted(result, NINETY_ONE_STAGE.typed_case)
            self.assertGreater(len(served), dashboard_served)

    def test_envelope_ok_refuses_nonempty_application_error_fields(self):
        for field in CONTRADICTORY_FIELDS:
            for value in ("synthetic_read_failure", {"code": "synthetic"}, [{"code": "synthetic"}], 1, True):
                with self.subTest(field=field, value=value):
                    self.assertFalse(governed.envelope_ok({"success": True, "data": {"ok": True}, field: value}))
        for empty in (None, "", [], {}):
            with self.subTest(empty=empty):
                self.assertTrue(governed.envelope_ok({"success": True, "data": {}, "error_code": empty,
                                                      "error": empty, "errors": empty}))

        async def decode(payload):
            async def call_tool(_name, _args):
                return mcp_result(payload, False)
            return (await governed.mcp_call(SimpleNamespace(call_tool=call_tool), "get_change_plan", {}))[1]
        for field in CONTRADICTORY_FIELDS:
            with self.subTest(decoded=field):
                self.assertFalse(governed.envelope_ok(asyncio.run(decode({"success": True, "data": {},
                                                                          field: "synthetic"}))))


class NativeSavePolicyTests(unittest.TestCase):
    """HAMCP-641 R3: ``_native_save_problem`` judged on its own, one condition at a time."""

    def readback(self, **overrides):
        base = {"native_saves": 1, "native_saves_any": 1, "save_feed_live": True,
                "native_save_commands": 1, "native_save_commands_any": 1, "save_relay_live": True}
        base.update(overrides)
        return base

    def none(self):
        return {"native_saves": 0, "native_saves_any": 0, "native_save_commands": 0, "native_save_commands_any": 0}

    def test_control_exactly_the_expected_count_with_a_live_feed_passes(self):
        self.assertIsNone(governed._native_save_problem(self.readback(), 1))
        self.assertIsNone(governed._native_save_problem(self.readback(**self.none()), 0))

    def test_a_dead_feed_fails_even_when_the_counts_look_right(self):
        for live in (False, None, "yes", 1):
            with self.subTest(live=live):
                self.assertIn("not live", governed._native_save_problem(self.readback(save_feed_live=live), 1))
                self.assertIn("not live", governed._native_save_problem(
                    self.readback(save_feed_live=live, **self.none()), 0))

    def test_a_save_to_any_other_dashboard_fails_even_when_the_governed_count_is_right(self):
        self.assertIsNotNone(governed._native_save_problem(
            self.readback(native_saves=0, native_saves_any=1), 0))
        self.assertIsNotNone(governed._native_save_problem(
            self.readback(native_saves=1, native_saves_any=2), 1))

    def test_a_count_that_is_missing_wrong_or_not_an_int_fails(self):
        for key in ("native_saves", "native_saves_any"):
            for value in (None, 0, 2, True, 1.0, "1"):
                if value == 1 and type(value) is int:
                    continue
                with self.subTest(key=key, value=value):
                    self.assertIsNotNone(governed._native_save_problem(self.readback(**{key: value}), 1))

    def test_the_count_since_the_plan_must_match_when_reported(self):
        self.assertIsNone(governed._native_save_problem(
            self.readback(native_saves_since_plan=1, native_save_commands_since_plan=1), 1))
        for key in ("native_saves_since_plan", "native_save_commands_since_plan"):
            for value in (0, 2, None):
                with self.subTest(key=key, since_plan=value):
                    self.assertIsNotNone(governed._native_save_problem(self.readback(**{key: value}), 1))

    # -- R3 (Codex r2): a save Core REJECTS fires no lovelace_updated event; the relay still counts the command
    def test_a_dead_or_absent_relay_fails_even_when_every_count_looks_right(self):
        for live in (False, None, "yes", 1):
            with self.subTest(live=live):
                self.assertIn("relay was not live", governed._native_save_problem(
                    self.readback(save_relay_live=live), 1))
                self.assertIn("relay was not live", governed._native_save_problem(
                    self.readback(save_relay_live=live, **self.none()), 0))
        self.assertIn("relay was not live", governed._native_save_problem(
            {"native_saves": 0, "native_saves_any": 0, "save_feed_live": True}, 0))

    def test_a_rejected_save_command_fails_although_no_event_was_fired(self):
        # events say zero (Core rejected it, no lovelace_updated), the relay saw the command
        self.assertIn("save commands", governed._native_save_problem(
            self.readback(native_save_commands=1, native_save_commands_any=1,
                          native_saves=0, native_saves_any=0), 0))
        # one accepted save plus one rejected extra: events say 1, commands say 2
        self.assertIn("save commands", governed._native_save_problem(
            self.readback(native_save_commands=2, native_save_commands_any=2), 1))

    def test_a_save_command_to_any_other_dashboard_fails_even_when_the_governed_count_is_right(self):
        self.assertIsNotNone(governed._native_save_problem(
            self.readback(native_save_commands=1, native_save_commands_any=2), 1))
        self.assertIsNotNone(governed._native_save_problem(
            self.readback(native_save_commands=0, native_save_commands_any=1, **{"native_saves": 0,
                                                                                    "native_saves_any": 0}), 0))

    def test_a_command_count_that_is_missing_wrong_or_not_an_int_fails(self):
        for key in ("native_save_commands", "native_save_commands_any"):
            for value in (None, 0, 2, True, 1.0, "1"):
                with self.subTest(key=key, value=value):
                    self.assertIsNotNone(governed._native_save_problem(self.readback(**{key: value}), 1))


class StageProxy(FakeProxy):
    def __init__(self):
        super().__init__()
        self.received = 0

    def request(self, count=1):
        self.received += count
        self.entries.extend({"method": "initialize", "protocol": ev.PROTOCOL} for _ in range(count))


# Health read variants, each still carrying the stage's expected version in data.server.version.
HEALTH_VARIANTS = {
    "failed": ({"success": False}, False),
    "mcp_error": ({"success": True}, True),
    "codex_failed_mcp_error_code": ({"success": False, "error_code": "synthetic_health_failure"}, True),
    "missing_success": ({}, False),
    "error_code": ({"success": True, "error_code": "synthetic_health_failure"}, False),
    "error": ({"success": True, "error": "synthetic health failure"}, False),
    "errors": ({"success": True, "errors": [{"code": "synthetic_health_failure"}]}, False),
}


class FakeStageSession:
    """One stage's Engineering MCP: the health read, then the real dashboard and typed flows."""

    TYPED_TOOLS = frozenset(entry[0] for entry in governed.TYPED_TABLE.values())
    peer_contacts = 0  # HAMCP-897: Engineering asks ha-mcp nothing

    def __init__(self, proxy, stage, core_version, version, health="ok"):
        self.proxy, self.stage, self.version, self.health = proxy, stage, version, health
        self.dashboard = FakeDashboardSession(proxy, stage)
        self.typed = FakeTypedSession(proxy, stage, core_version)
        self.typed_phase, self.calls = False, []

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False

    async def initialize(self):
        self.proxy.request(self.peer_contacts)

    async def call_tool(self, name, args):
        self.calls.append(name)
        if name == "get_server_health":
            data = {"server": {"version": self.version}, "upstream_read_gateway": {}}
            if self.health == "ok":
                return mcp_result({"success": True, "operation": name, "data": data}, False)
            envelope, is_error = HEALTH_VARIANTS[self.health]
            return mcp_result(dict(envelope, operation=name, data=data), is_error)
        self.typed_phase = self.typed_phase or name in self.TYPED_TOOLS
        return await (self.typed if self.typed_phase else self.dashboard).call_tool(name, args)


class StageHealthTests(Harness):
    """Residual A: the ACTUAL run_stages / run_stage / mcp_call health read, then the real pipeline."""

    def run_stages(self, configuration, bad_stage=None, health="ok", *, contacts=0, control=None):
        stages = governed.STAGES_BY_CONFIGURATION[configuration]
        plan = governed.Plan("amd64", {}, {"version": self.core_version}, governed.LANE_IMAGE,
                             ev.ENGINEERING_VERSION, self.base / "work", "governed91-health-amd64",
                             governed.empty_evidence(configuration), configuration)
        proxy = StageProxy()
        sessions, order = [], list(stages)
        (self.base / "work").mkdir()

        events, relay = FakeCoreEvents(), FakeCoreRelay()

        def client_session(*_args, **_kwargs):
            stage = order.pop(0)
            session = FakeStageSession(proxy, stage, self.core_version, ev.ENGINEERING_VERSION,
                                       health if stage.key == bad_stage else "ok")
            session.typed.events = session.dashboard.events = events
            session.dashboard.relay = relay
            session.peer_contacts = contacts
            sessions.append(session)
            return session

        @contextlib.asynccontextmanager
        async def transport(*_args, **_kwargs):
            yield (None, None, None)

        docker_calls = []

        def docker(*args, **_kwargs):
            docker_calls.append(args)
            text = "amd64" if "{{.Architecture}}" in args else "sha256:" + "9" * 64
            return SimpleNamespace(returncode=0, stdout=text, stderr="")

        async def ingress(_plan_id):
            sessions[-1].dashboard.state = "approved"
            return {"rounds": [{"get_status": 200, "post_status": 200, "decision": "approved"}]}

        async def host_probe(_plan_id):
            return 403

        async def core_state(client, url, token, entity):
            return await sessions[-1].typed.state(client, url, token, entity)

        async def reset_core(_lane):
            return None

        self.control_urls = []

        def post_initialize(url):
            self.control_urls.append(url)
            if control is not None:
                raise control
            proxy.request()

        lane = governed.LaneContext(work=self.base / "work", data=self.base / "work" / "data",
                                    core_url="http://127.0.0.1:1", token="synthetic-token", rest=None,
                                    socket=FakeCoreSocket(), proxy=proxy, peer_container="governed91-health-peer",
                                    upstream_version=stages[0].upstream_version, ingress=ingress,
                                    host_probe=host_probe, events=events, relay=relay)
        patch = unittest.mock.patch.object
        with patch(governed, "docker", docker), patch(governed, "peer_posts", lambda *_a: proxy.received), \
                patch(governed, "post_initialize", post_initialize), \
                patch(governed, "_wait_ready", lambda *_a: True), patch(governed, "core_state", core_state), \
                patch(governed, "reset_core", reset_core), patch(governed.asyncio, "sleep", _no_sleep), \
                patch(mcp, "ClientSession", client_session), \
                patch(mcp_transport, "streamablehttp_client", transport):
            asyncio.run(governed.run_stages(plan, lane))
        self.assertEqual([s.stage.key for s in sessions], [s.key for s in stages])
        for stage in stages:
            self.assertIn(("rm", "-f", f"{plan.identity}-engineering-{stage.key}"), docker_calls)
        return plan.evidence, {s.stage.key: s for s in sessions}

    def test_control_healthy_stage_reads_are_accepted(self):
        for configuration in ("91_only",):
            with self.subTest(configuration=configuration):
                self.setUp()
                try:
                    evidence, sessions = self.run_stages(configuration)
                    result = self.pipeline(evidence, configuration=configuration)
                    for stage in governed.STAGES_BY_CONFIGURATION[configuration]:
                        self.assertNotIn("failure", evidence["stages"][stage.key])
                        self.assertEqual(evidence["stages"][stage.key]["identity"]["engineering_version"],
                                         sessions[stage.key].version)
                        for case in stage.cases:
                            self.assertEqual(result["cases"][case]["status"], "passed",
                                             result["cases"][case]["reason"])
                    self.assertEqual(result["manifest"]["result"], "PASS")
                    self.assertEqual(result["gate"]["acceptance"][configuration], "ACCEPTED")
                    self.assertEqual(result["gate_code"], 0)
                finally:
                    self.tearDown()

    def test_the_control_request_goes_through_the_proxy_after_the_stage(self):
        evidence, _ = self.run_stages("91_only")
        self.assertEqual(self.control_urls, [f"http://127.0.0.1:{governed.PROXY_PORT}{governed.STRICT_PATH}"])
        self.assertEqual(evidence["stages"]["91_only"]["peer_log"], ev.QUIET_PEER_LOG)
        self.assertEqual(evidence["stages"]["91_only"]["protocols"], [ev.PROTOCOL])

    def test_a_contact_with_ha_mcp_during_the_stage_is_not_accepted(self):
        evidence, _ = self.run_stages("91_only", contacts=1)
        result = self.pipeline(evidence, configuration="91_only")
        for case in governed.CASES:
            self.assert_rejected(result, case, "a request from Engineering")

    def test_a_control_request_that_does_not_arrive_is_not_accepted(self):
        import httpx
        for error in (httpx.ConnectError("synthetic"), OSError("synthetic")):
            with self.subTest(error=type(error).__name__):
                self.setUp()
                try:
                    evidence, _ = self.run_stages("91_only", control=error)
                    self.assertNotIn("failure", evidence["stages"]["91_only"])
                    result = self.pipeline(evidence, configuration="91_only")
                    for case in governed.CASES:
                        self.assert_rejected(result, case, "control missing")
                finally:
                    self.tearDown()

    def assert_health_refused(self, configuration, stage_key):
        for health in HEALTH_VARIANTS:
            with self.subTest(stage=stage_key, health=health):
                self.setUp()
                try:
                    evidence, sessions = self.run_stages(configuration, stage_key, health)
                    result = self.pipeline(evidence, configuration=configuration)
                    self.assertEqual(result["gate"]["acceptance"][configuration], "NOT ACCEPTED")
                    staged = evidence["stages"][stage_key]
                    # The stage ended at the health read: no governed call ran on it, no version counted.
                    self.assertEqual(sessions[stage_key].calls, ["get_server_health"])
                    self.assertEqual(staged.get("failure"), "engineering_health_read_failed")
                    self.assertNotIn("engineering_version", staged["identity"])
                    fragment = "stage refused: engineering_health_read_failed"
                    for case in STAGE[stage_key].cases:
                        self.assert_rejected(result, case, fragment)
                    for case in STAGE[stage_key].cases:
                        self.assertEqual(result["cases"][case]["observed"]["stage_failure"],
                                         "engineering_health_read_failed")
                        entry = next(c for c in result["manifest"]["cases"] if c["name"] == case)
                        self.assertEqual(entry["status"], "failed")
                finally:
                    self.tearDown()

    def test_errored_health_read_on_the_current_9_1_stage_is_not_accepted(self):
        self.assert_health_refused("91_only", "91_only")


# --------------------------------------------------------------------------
# HAMCP-638 R670-02: a fan or helper has no Core-side call counter, so the public lane proves
# its one Core service call from Core's own call_service bus event, read over an own admin
# websocket that was subscribed before the first operation.  A peer count of zero proves nothing.
# --------------------------------------------------------------------------

CORE_EVENT_TOOLS = ("control_fan", "control_helper")
EVENT_OPS = tuple(op for op, (tool, _a, _e) in governed.TYPED_TABLE.items() if tool in CORE_EVENT_TOOLS)
# (domain whose events are broken, first operation of that domain)
EVENT_FAULT_OPS = (("fan", "fan_turn_on"),
                   ("input_boolean", "helper_input_boolean_turn_on"),
                   ("input_number", "helper_input_number_set_value"),
                   ("input_select", "helper_input_select_select_option"))
MISSING = object()


class CoreCallEventRecordTests(Harness):
    """Record level: the stored facts of a fan or helper must show exactly one Core call_service."""

    def test_the_fan_and_helper_operations_are_the_counted_ones(self):
        self.assertEqual(len([op for op in EVENT_OPS if op.startswith("fan_")]), 3)
        self.assertEqual(len([op for op in EVENT_OPS if op.startswith("helper_")]), 4)

    def refused(self, op, field, value, fragment):
        specs = ev.specs_for(TYPED, self.core_version)
        if value is MISSING:
            del specs[op]["facts"][field]
        else:
            specs[op]["facts"][field] = value
        result = self.pipeline(self.good(typed=rebuild(TYPED, specs, self.core_version)))
        self.assert_rejected(result, TYPED, fragment)

    def test_absent_two_or_non_integer_core_call_events_fail_for_fan_and_helper(self):
        for op in EVENT_OPS:
            for value in (0, 2, True, None, "1", 1.0, MISSING):
                with self.subTest(op=op, value=value):
                    self.setUp()
                    try:
                        self.refused(op, "core_call_events", value, "call_service event")
                    finally:
                        self.tearDown()

    def test_a_duplicate_that_reaches_core_again_fails_for_fan_and_helper(self):
        for op in EVENT_OPS:
            for value in (1, 2, False, None, MISSING):
                with self.subTest(op=op, value=value):
                    self.setUp()
                    try:
                        self.refused(op, "duplicate_core_call_events", value, "call_service event")
                    finally:
                        self.tearDown()

    def test_a_missing_or_inactive_subscription_fails_closed_for_fan_and_helper(self):
        for op in EVENT_OPS:
            for value in (False, None, 1, "true", MISSING):
                with self.subTest(op=op, value=value):
                    self.setUp()
                    try:
                        self.refused(op, "core_event_subscription", value, "subscription")
                    finally:
                        self.tearDown()

    def test_peer_contact_is_still_refused_beside_a_correct_core_event(self):
        for op in EVENT_OPS:
            with self.subTest(op=op):
                self.setUp()
                try:
                    self.refused(op, "upstream_dispatches", 1, "reached the ha-mcp peer")
                finally:
                    self.tearDown()

    def test_the_power_counter_is_still_the_power_proof(self):
        # R670-02 changes nothing for power: its synthetic_service_calls counter stays required.
        self.setUp()
        try:
            specs = ev.specs_for(TYPED, self.core_version)
            specs["power_light_turn_on"]["readback"]["synthetic_service_calls"] -= 1
            result = self.pipeline(self.good(typed=rebuild(TYPED, specs, self.core_version)))
            self.assert_rejected(result, TYPED, "readback mismatch")
        finally:
            self.tearDown()


class CoreCallEventFlowTests(FlowHarness):
    """The ACTUAL typed_flow: it reads Core's events around each public operation, then the pipeline."""

    def assert_event_refused(self, result, evidence, op, fragment):
        self.assert_rejected(result, TYPED, "operation ")
        observed = result["cases"][TYPED]["observed"]
        self.assertIn({"failure": f"{op}_not_verified"}, observed["diagnostics"])
        record = next(r for r in evidence[TYPED]["operations"] if r["id"] == op)
        self.assertFalse(record["verified"])
        stored = next(r for r in observed["operations"] if r["id"] == op)
        problem = governed.operation_problem(stored, governed.case_context(TYPED, observed))
        self.assertIsNotNone(problem)
        self.assertIn(fragment, problem)
        return record

    def test_exactly_one_event_per_operation_and_none_on_replay_is_accepted(self):
        result, evidence, session = self.run_typed(NINETY_ONE_STAGE)
        self.assert_accepted(result, TYPED)
        for record in evidence[TYPED]["operations"]:
            facts = record["facts"]
            with self.subTest(op=record["id"]):
                self.assertIs(facts["core_event_subscription"], True)
                self.assertEqual((facts["core_call_events"], facts["duplicate_core_call_events"], facts["upstream_dispatches"]),
                                 (1, 0, 0))
        self.assertEqual(len(session.events.events), len(governed.TYPED_TABLE))

    def test_no_event_two_events_or_a_replayed_core_call_is_refused_for_fan_and_helper(self):
        for domain, op in EVENT_FAULT_OPS:
            for mode, fragment in (("none", "exactly one call_service event"),
                                   ("two", "exactly one call_service event"),
                                   ("duplicate", "another Core call_service event")):
                with self.subTest(domain=domain, mode=mode):
                    self.setUp()
                    try:
                        result, evidence, _session = self.run_typed(NINETY_ONE_STAGE, event_fault=(domain, mode))
                        record = self.assert_event_refused(result, evidence, op, fragment)
                        expected = {"none": (0, 0), "two": (2, 0), "duplicate": (1, 1)}[mode]
                        self.assertEqual((record["facts"]["core_call_events"],
                                          record["facts"]["duplicate_core_call_events"]), expected)
                        # Nothing reached the peer: the refusal is Core's, not the peer's.
                        self.assertEqual(record["facts"]["upstream_dispatches"], 0)
                    finally:
                        self.tearDown()

    def test_an_event_from_before_the_operation_is_not_counted(self):
        result, evidence, session = self.run_typed(NINETY_ONE_STAGE, events="stale")
        self.assert_accepted(result, TYPED)
        record = next(r for r in evidence[TYPED]["operations"] if r["id"] == "fan_turn_on")
        self.assertEqual((record["facts"]["core_call_events"], record["facts"]["duplicate_core_call_events"]), (1, 0))
        self.assertEqual(len(session.events.events), len(governed.TYPED_TABLE) + 1)

    def test_a_missing_or_unsubscribed_event_feed_fails_closed(self):
        for events in ("missing", "unsubscribed"):
            with self.subTest(events=events):
                self.setUp()
                try:
                    result, evidence, _session = self.run_typed(NINETY_ONE_STAGE, events=events)
                    record = self.assert_event_refused(result, evidence, "fan_turn_on", "subscription")
                    self.assertIs(record["facts"]["core_event_subscription"], False)
                finally:
                    self.tearDown()

    def test_a_dead_event_reader_fails_closed(self):
        self.setUp()
        try:
            # The reader died mid-lane: whatever it counted is not an observation.
            events = FakeCoreEvents()
            events.failed = True
            plan, evidence = self.flow_plan(NINETY_ONE_STAGE, TYPED)
            proxy = FakeProxy()
            session = FakeTypedSession(proxy, NINETY_ONE_STAGE, self.core_version)
            session.events = events
            flow = governed.typed_flow(plan, NINETY_ONE_STAGE, session, proxy, "http://127.0.0.1:1", "synthetic-token",
                                       events)
            with unittest.mock.patch.object(governed, "core_state", session.state), \
                    unittest.mock.patch.object(governed.asyncio, "sleep", _no_sleep):
                asyncio.run(governed.guarded(plan, TYPED, flow))
            result = self.pipeline(evidence, configuration=NINETY_ONE_STAGE.configuration)
            self.assert_event_refused(result, evidence, "fan_turn_on", "subscription")
        finally:
            self.tearDown()

    def test_an_event_for_another_entity_or_service_is_not_the_operations_call(self):
        self.setUp()
        try:
            result, evidence, session = self.run_typed(NINETY_ONE_STAGE)
            self.assert_accepted(result, TYPED)
            # Same run, but Core's one fan event names another entity: the operation has none.
            self.setUp()
            events = FakeCoreEvents()
            events.emit("fan", "turn_on", "fan.other")
            events.emit("light", "turn_on", governed.FAN)
            events.emit("fan", "set_percentage", governed.FAN)
            self.assertEqual(events.count(0, "fan", "turn_on", governed.FAN), 0)
            events.emit("fan", "turn_on", governed.FAN, listed=True)
            self.assertEqual(events.count(0, "fan", "turn_on", governed.FAN), 1)
            self.assertEqual(events.count(events.mark(), "fan", "turn_on", governed.FAN), 0)
        finally:
            self.tearDown()


class FakeEventWebsocket:
    def __init__(self, incoming):
        self.incoming, self.sent = list(incoming), []

    async def send_json(self, message):
        self.sent.append(message)

    async def receive_json(self):
        if not self.incoming:
            raise ConnectionResetError("synthetic close")
        return self.incoming.pop(0)


def event_frame(domain, service, entity, ident=1, event_type="call_service"):
    return {"id": ident, "type": "event", "event": {"event_type": event_type, "data": {
        "domain": domain, "service": service, "service_data": {"entity_id": entity}}}}


HANDSHAKE = ({"type": "auth_required"}, {"type": "auth_ok"})
SUBSCRIBED = ({"id": 1, "type": "result", "success": True, "result": None},
              {"id": 2, "type": "result", "success": True, "result": None})


def save_frame(url_path, ident=2, event_type="lovelace_updated"):
    return {"id": ident, "type": "event", "event": {"event_type": event_type, "data": {"url_path": url_path}}}


class CoreEventsSubscriptionTests(unittest.TestCase):
    """The lane's own admin websocket: authenticated, subscribed to call_service, read by its own reader."""

    def attach(self, *frames):
        events = governed.CoreEvents("ws://synthetic", "synthetic-token")
        ws = FakeEventWebsocket(frames)

        async def run():
            try:
                await events.attach(ws)
            finally:
                if events.reader is not None:
                    await events.reader

        return events, ws, run

    def test_it_authenticates_then_subscribes_to_call_service_only_after_auth_ok(self):
        events, ws, run = self.attach(*HANDSHAKE, *SUBSCRIBED)
        asyncio.run(run())
        self.assertEqual(ws.sent, [{"type": "auth", "access_token": "synthetic-token"},
                                   {"id": 1, "type": "subscribe_events", "event_type": "call_service"},
                                   {"id": 2, "type": "subscribe_events", "event_type": "lovelace_updated"}])
        self.assertTrue(events.subscribed)

    def test_a_refused_save_subscription_is_not_active_and_stops_the_lane(self):
        events, ws, run = self.attach(*HANDSHAKE, {"id": 1, "type": "result", "success": True, "result": None},
                                      {"id": 2, "type": "result", "success": False, "error": {"code": "unauthorized"}})
        with self.assertRaises(governed.LaneFailure):
            asyncio.run(run())
        self.assertFalse(events.active)

    def test_save_events_are_counted_per_dashboard_only_from_the_save_subscription(self):
        events, ws, run = self.attach(
            *HANDSHAKE, *SUBSCRIBED,
            save_frame("lane-dashboard"), save_frame("lane-dashboard"), save_frame("energy"),
            save_frame("lane-dashboard", ident=1), save_frame("lane-dashboard", event_type="state_changed"),
            {"id": 2, "type": "event", "event": []}, {"id": 2, "type": "event", "event": {
                "event_type": "lovelace_updated", "data": None}})
        asyncio.run(run())
        # ``run`` ends with the synthetic close, so the feed is read as dead: counts are withheld (None).
        self.assertTrue(events.failed)
        self.assertEqual(events.save_counts(0, "lane-dashboard"),
                         {"native_saves": None, "native_saves_any": None, "save_feed_live": False})
        events.failed = False
        self.assertEqual(events.save_counts(0, "lane-dashboard"),
                         {"native_saves": 2, "native_saves_any": 4, "save_feed_live": True})
        self.assertEqual(events.save_counts(events.mark_saves(), "lane-dashboard"),
                         {"native_saves": 0, "native_saves_any": 0, "save_feed_live": True})

    def test_a_refused_subscription_is_not_active_and_stops_the_lane(self):
        events, ws, run = self.attach(*HANDSHAKE, {"id": 1, "type": "result", "success": False,
                                                   "error": {"code": "unauthorized"}}, SUBSCRIBED[1])
        with self.assertRaises(governed.LaneFailure):
            asyncio.run(run())
        self.assertFalse(events.active)

    def test_a_failed_authentication_stops_before_any_subscription(self):
        events, ws, run = self.attach({"type": "auth_required"}, {"type": "auth_invalid"})
        with self.assertRaises(governed.LaneFailure):
            asyncio.run(run())
        self.assertEqual(ws.sent, [{"type": "auth", "access_token": "synthetic-token"}])
        self.assertFalse(events.active)

    def test_the_reader_records_events_and_a_dead_socket_deactivates_the_feed(self):
        events, ws, run = self.attach(
            *HANDSHAKE, *SUBSCRIBED,
            event_frame("fan", "turn_on", "fan.hamcp_contract_fan"),
            event_frame("fan", "turn_on", ["fan.hamcp_contract_fan"]),
            event_frame("fan", "turn_on", "fan.hamcp_contract_fan", ident=7),
            event_frame("fan", "turn_on", "fan.hamcp_contract_fan", event_type="state_changed"),
            {"id": 1, "type": "pong"})
        asyncio.run(run())
        self.assertEqual(events.count(0, "fan", "turn_on", "fan.hamcp_contract_fan"), 2)
        self.assertTrue(events.failed)
        self.assertFalse(events.active)

    def test_malformed_event_frames_are_ignored(self):
        events = governed.CoreEvents("ws://synthetic", "synthetic-token")
        for frame in ({}, {"id": 1, "type": "event"}, {"id": 1, "type": "event", "event": []},
                      {"id": 1, "type": "event", "event": {"event_type": "call_service", "data": None}},
                      {"id": 1, "type": "event", "event": {"event_type": "call_service",
                                                           "data": {"domain": "fan", "service": "turn_on",
                                                                    "service_data": {"entity_id": 5}}}}):
            events.ingest(frame)
        self.assertEqual(events.count(0, "fan", "turn_on", "fan.hamcp_contract_fan"), 0)


if __name__ == "__main__":
    unittest.main()
