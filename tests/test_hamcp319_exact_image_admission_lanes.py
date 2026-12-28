"""HAMCP-319 design section 5.1 exact-image admission lanes (offline).

Covers the support-window derivation of the lanes, the lane manifest writer and
gate in ``scripts/exact_image_admission_lanes.py``, and the ``ci.yml`` wiring.
Required negatives: a missing lane, a listed-but-unexecuted case and a dormant
lane reported as a pass each fail. Nothing here runs Docker, reaches a network
or reads a live system.
"""

from __future__ import annotations

import copy
import importlib.util
import json
from pathlib import Path
import re
import sys
import tempfile
import unittest

import yaml

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT / "tests") not in sys.path:
    sys.path.append(str(ROOT / "tests"))
from support.support_window_matrix import support_window  # noqa: E402
from support import governed91_evidence  # noqa: E402

WORKFLOW = ROOT / ".github/workflows/ci.yml"
LANES_JOB = "exact-image-admission-lanes"
GATE_JOB = "exact-image-admission-manifest-gate"
COMMIT = "c" * 40
def lanes_module():
    spec = importlib.util.spec_from_file_location(
        "exact_image_admission_lanes_under_test", ROOT / "scripts/exact_image_admission_lanes.py")
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module  # dataclasses resolve the module by name
    spec.loader.exec_module(module)
    return module


LANES = lanes_module()


GATEWAY_CASE = "91_parity_read_gateway_acceptance"


def active_matrix():
    """The lanes CI runs: always active, on both architectures."""

    return support_window().strict_full_matrix()


def dormant_matrix():
    """Synthetic: the writer and the gate still handle a lane that is not executed."""

    return {"include": [{**row, "state": "dormant", "dormant_reason": "not executed: synthetic"}
                        for row in active_matrix()["include"]]}


def passing_results(row):
    """Every listed case of an active row, passed."""

    results = {}
    for name in LANES.CASES[row["configuration"]]:
        observed = {}
        if name in governed91_evidence.governed.REQUIRED_OPERATIONS:
            # Governed cases pass only with their executed, readback-bound operation evidence.
            observed = governed91_evidence.passing_observed(name)
        results[name] = LANES.case_result(name, "passed", observed=observed)
    return results


def manifests_for(matrix, *, results=None):
    out = []
    for row in matrix["include"]:
        lane_results = {} if row["state"] == "dormant" else (results or passing_results)(row)
        out.append(LANES.build_manifest(row, COMMIT, lane_results))
    return out


class SupportWindowStrictFullTests(unittest.TestCase):
    def test_the_lanes_are_active_on_both_architectures(self):
        sw = support_window()
        rows = active_matrix()["include"]
        self.assertEqual([(r["configuration"], r["architecture"]) for r in rows],
                         [("91_only", "amd64"), ("91_only", "arm64")])
        self.assertEqual({(r["configuration"], r["architecture"]) for r in rows}, set(LANES.REQUIRED_LANES))
        for row in rows:
            with self.subTest(architecture=row["architecture"]):
                self.assertEqual(row["runner"], sw.RUNNERS[row["architecture"]])
                self.assertEqual((row["state"], row["dormant_reason"], row["support_slot"]), ("active", "", "current"))
                self.assertNotIn("peers", row)

    def test_every_listed_case_name_is_unique_and_well_formed(self):
        self.assertEqual(set(LANES.CASES), {"91_only"})
        for configuration, names in LANES.CASES.items():
            self.assertEqual(len(set(names)), len(names), configuration)
            for name in names:
                self.assertRegex(name, LANES.CASE_NAME)


class ManifestWriterTests(unittest.TestCase):
    def setUp(self):
        self.rows = {(r["configuration"], r["architecture"]): r for r in dormant_matrix()["include"]}
        self.active = {(r["configuration"], r["architecture"]): r for r in active_matrix()["include"]}

    def test_dormant_lane_is_not_executed_with_reason_on_every_case(self):
        row = self.rows["91_only", "arm64"]
        manifest = LANES.build_manifest(row, COMMIT, {})
        self.assertEqual(set(manifest), LANES.MANIFEST_KEYS)
        self.assertEqual(manifest["result"], "NOT_EXECUTED")
        self.assertEqual(manifest["executed_count"], 0)
        self.assertEqual(manifest["case_count"], len(LANES.CASES["91_only"]))
        self.assertEqual(manifest["dormant_reason"], row["dormant_reason"])
        for case in manifest["cases"]:
            self.assertEqual(case["status"], "not_executed")
            self.assertEqual(case["reason"], row["dormant_reason"])

    def test_dormant_lane_with_any_case_result_refuses(self):
        row = self.rows["91_only", "amd64"]
        result = {GATEWAY_CASE: LANES.case_result(GATEWAY_CASE, "passed")}
        with self.assertRaises(LANES.LaneFailure) as caught:
            LANES.build_manifest(row, COMMIT, result)
        self.assertEqual(str(caught.exception), "manifest_dormant_lane_has_case_results")
        with self.assertRaises(LANES.LaneFailure):
            LANES.build_manifest({**row, "dormant_reason": ""}, COMMIT, {})

    def test_active_lane_with_every_case_passed_is_pass(self):
        row = self.active["91_only", "amd64"]
        manifest = LANES.build_manifest(row, COMMIT, passing_results(row))
        self.assertEqual(manifest["result"], "PASS")
        self.assertEqual(manifest["executed_count"], manifest["case_count"])
        self.assertEqual(manifest["skips"], [])
        self.assertEqual([case["name"] for case in manifest["cases"]], list(LANES.CASES["91_only"]))

    def test_active_lane_missing_case_is_recorded_not_executed_and_fails(self):
        row = self.active["91_only", "arm64"]
        results = passing_results(row)
        del results[GATEWAY_CASE]
        manifest = LANES.build_manifest(row, COMMIT, results)
        self.assertEqual(manifest["result"], "FAIL")
        self.assertEqual(manifest["executed_count"], manifest["case_count"] - 1)
        missing = next(c for c in manifest["cases"] if c["name"] == GATEWAY_CASE)
        self.assertEqual(missing["status"], "not_executed")
        self.assertTrue(missing["reason"])

    def test_skip_needs_reason_and_is_listed_and_fails(self):
        row = self.active["91_only", "amd64"]
        results = passing_results(row)
        results[GATEWAY_CASE] = LANES.case_result(GATEWAY_CASE, "skipped", reason="synthetic skip")
        manifest = LANES.build_manifest(row, COMMIT, results)
        self.assertEqual(manifest["result"], "FAIL")
        self.assertEqual(manifest["skips"], [{"case": GATEWAY_CASE, "reason": "synthetic skip"}])
        results[GATEWAY_CASE]["reason"] = ""
        with self.assertRaisesRegex(LANES.LaneFailure, "manifest_skip_without_reason"):
            LANES.build_manifest(row, COMMIT, results)

    def test_unlisted_result_unknown_status_and_bad_commit_refuse(self):
        row = self.active["91_only", "amd64"]
        results = passing_results(row)
        results["91_unlisted_case"] = LANES.case_result("91_unlisted_case", "passed")
        with self.assertRaisesRegex(LANES.LaneFailure, "manifest_unlisted_case_result"):
            LANES.build_manifest(row, COMMIT, results)
        results = passing_results(row)
        results[GATEWAY_CASE]["status"] = "not_executed"
        with self.assertRaisesRegex(LANES.LaneFailure, "manifest_case_status_invalid"):
            LANES.build_manifest(row, COMMIT, results)
        with self.assertRaisesRegex(LANES.LaneFailure, "manifest_engineering_commit_invalid"):
            LANES.build_manifest(row, "not-a-commit", passing_results(row))
        with self.assertRaisesRegex(LANES.LaneFailure, "manifest_row_invalid"):
            LANES.build_manifest({**row, "configuration": "85_only"}, COMMIT, {})

    def test_write_manifest_command_exit_codes(self):
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory)
            dormant = self.rows["91_only", "amd64"]
            out = base / "dormant.json"
            self.assertEqual(LANES.main(["write-manifest", "--row", json.dumps(dormant), "--engineering-commit",
                                         COMMIT, "--cases-dir", str(base / "absent"), "--output", str(out)]), 0)
            self.assertEqual(json.loads(out.read_text())["result"], "NOT_EXECUTED")
            active = self.active["91_only", "amd64"]
            cases = base / "cases"
            cases.mkdir()
            self.assertEqual(LANES.main(["write-manifest", "--row", json.dumps(active), "--engineering-commit",
                                         COMMIT, "--cases-dir", str(cases), "--output", str(out)]), 1)
            self.assertEqual(json.loads(out.read_text())["executed_count"], 0)
            for name, value in passing_results(active).items():
                (cases / f"{name}.json").write_text(json.dumps(value))
            self.assertEqual(LANES.main(["write-manifest", "--row", json.dumps(active), "--engineering-commit",
                                         COMMIT, "--cases-dir", str(cases), "--output", str(out)]), 0)
            self.assertEqual(json.loads(out.read_text())["result"], "PASS")


class GateTests(unittest.TestCase):
    def setUp(self):
        self.matrix = active_matrix()
        self.manifests = manifests_for(self.matrix)
        self.dormant_matrix = dormant_matrix()
        self.dormant_manifests = manifests_for(self.dormant_matrix)

    def verify(self, manifests=None, matrix=None, commit=COMMIT):
        return LANES.verify_manifests(self.manifests if manifests is None else manifests,
                                      self.matrix if matrix is None else matrix, commit)

    def lane(self, manifests, configuration, architecture):
        return next(m for m in manifests if (m["configuration"], m["architecture"]) == (configuration, architecture))

    def test_active_lanes_pass_and_dormant_lanes_pass_the_gate(self):
        acceptance, errors = self.verify()
        self.assertEqual(errors, [])
        self.assertEqual(acceptance["91_only"], "ACCEPTED")
        acceptance, errors = self.verify(self.dormant_manifests, self.dormant_matrix)
        self.assertEqual(errors, [])
        self.assertEqual(acceptance["91_only"], "NOT ACCEPTED (dormant: not executed)")

    def test_missing_lane_fails(self):
        for configuration, architecture in sorted(LANES.REQUIRED_LANES):
            with self.subTest(lane=(configuration, architecture)):
                manifests = [m for m in self.manifests
                             if (m["configuration"], m["architecture"]) != (configuration, architecture)]
                acceptance, errors = self.verify(manifests)
                self.assertTrue(any("missing lane" in e for e in errors), errors)
                self.assertTrue(acceptance[configuration].startswith("NOT ACCEPTED"))
                self.assertNotEqual(acceptance[configuration], "NOT ACCEPTED (dormant: not executed)")

    def test_lane_missing_from_derived_matrix_fails(self):
        matrix = {"include": [r for r in self.matrix["include"]
                              if (r["configuration"], r["architecture"]) != ("91_only", "arm64")]}
        _acceptance, errors = self.verify(matrix=matrix)
        self.assertTrue(any("missing from the derived matrix" in e for e in errors), errors)

    def test_listed_but_unexecuted_case_fails(self):
        def results(row):
            value = passing_results(row)
            value.pop(GATEWAY_CASE)
            return value

        acceptance, errors = self.verify(manifests_for(self.matrix, results=results))
        self.assertTrue(any("listed but not executed: " + GATEWAY_CASE in e for e in errors), errors)
        self.assertEqual(acceptance["91_only"], "NOT ACCEPTED")

    def test_edited_manifest_claiming_pass_with_unexecuted_case_fails(self):
        manifests = copy.deepcopy(self.manifests)
        lane = self.lane(manifests, "91_only", "amd64")
        lane["cases"][1]["status"] = "not_executed"
        _acceptance, errors = self.verify(manifests)
        self.assertTrue(any("listed but not executed" in e for e in errors), errors)
        self.assertTrue(any("executed count" in e for e in errors), errors)

    def test_dormant_lane_reported_as_pass_fails(self):
        for architecture in ("amd64", "arm64"):
            with self.subTest(architecture=architecture):
                manifests = copy.deepcopy(self.dormant_manifests)
                lane = self.lane(manifests, "91_only", architecture)
                lane["result"] = "PASS"
                acceptance, errors = self.verify(manifests, self.dormant_matrix)
                self.assertTrue(any("dormant lane reported 'PASS'" in e for e in errors), errors)
                self.assertEqual(acceptance["91_only"], "NOT ACCEPTED")

    def test_dormant_lane_claiming_executed_cases_fails(self):
        manifests = copy.deepcopy(self.dormant_manifests)
        lane = self.lane(manifests, "91_only", "amd64")
        lane["cases"][0]["status"] = "passed"
        lane["executed_count"] = 1
        _acceptance, errors = self.verify(manifests, self.dormant_matrix)
        self.assertTrue(any("dormant lane reports executed cases" in e for e in errors), errors)

    def test_state_differing_from_derived_matrix_fails(self):
        manifests = copy.deepcopy(self.manifests)
        self.lane(manifests, "91_only", "amd64")["state"] = "dormant"
        _acceptance, errors = self.verify(manifests)
        self.assertTrue(any("differs from the derived state" in e for e in errors), errors)
        # An active derived lane cannot be satisfied by a dormant manifest.
        row = next(r for r in self.matrix["include"] if r["configuration"] == "91_only")
        dormant = LANES.build_manifest({**row, "state": "dormant", "dormant_reason": "x"}, COMMIT, {})
        manifests = [m for m in self.manifests
                     if (m["configuration"], m["architecture"]) != ("91_only", row["architecture"])] + [dormant]
        _acceptance, errors = self.verify(manifests)
        self.assertTrue(errors)

    def test_commit_schema_and_case_list_mismatches_fail(self):
        _acceptance, errors = self.verify(commit="e" * 40)
        self.assertTrue(any("Engineering commit" in e for e in errors), errors)
        # A manifest of the former schema, with the ha-mcp image list, is not this lane's evidence.
        manifests = copy.deepcopy(self.manifests)
        self.lane(manifests, "91_only", "arm64")["images"] = []
        acceptance, errors = self.verify(manifests)
        self.assertTrue(any("manifest schema is not" in e for e in errors), errors)
        self.assertEqual(acceptance["91_only"], "NOT ACCEPTED")
        manifests = copy.deepcopy(self.manifests)
        self.lane(manifests, "91_only", "amd64")["cases"].pop()
        _acceptance, errors = self.verify(manifests)
        self.assertTrue(any("case list differs" in e for e in errors), errors)

    def test_duplicate_and_unknown_manifests_fail(self):
        _acceptance, errors = self.verify(self.manifests + [copy.deepcopy(self.manifests[0])])
        self.assertTrue(any("more than one manifest" in e for e in errors), errors)
        stray = copy.deepcopy(self.manifests[0])
        stray["configuration"] = "86_only"
        _acceptance, errors = self.verify(self.manifests + [stray])
        self.assertTrue(any("not a section 5.1 lane" in e for e in errors), errors)

    def test_a_lane_with_one_executed_case_is_never_accepted(self):
        def one_only(row):
            return {GATEWAY_CASE: passing_results(row)[GATEWAY_CASE]}

        acceptance, errors = self.verify(manifests_for(self.matrix, results=one_only))
        self.assertEqual(acceptance["91_only"], "NOT ACCEPTED")
        self.assertTrue(any("91_only" in e and "listed but not executed" in e for e in errors), errors)

    def test_gate_command_reads_manifest_directory(self):
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory)
            (base / "m").mkdir()
            for manifest in self.manifests:
                LANES.write_json(base / "m" / f"{manifest['configuration']}-{manifest['architecture']}.json", manifest)
            args = ["gate", "--manifests-dir", str(base / "m"), "--admission-matrix", json.dumps(self.matrix),
                    "--engineering-commit", COMMIT, "--output", str(base / "gate.json")]
            self.assertEqual(LANES.main(args), 0)
            self.assertEqual(json.loads((base / "gate.json").read_text())["result"], "PASS")
            (base / "m" / "91_only-arm64.json").unlink()
            self.assertEqual(LANES.main(args), 1)
            self.assertEqual(json.loads((base / "gate.json").read_text())["result"], "FAIL")


class WorkflowWiringTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.text = WORKFLOW.read_text(encoding="utf-8")
        cls.workflow = yaml.safe_load(cls.text)
        cls.jobs = cls.workflow["jobs"]
        cls.lanes = cls.jobs[LANES_JOB]
        cls.gate = cls.jobs[GATE_JOB]
        cls.steps = {step.get("name"): step for step in cls.lanes["steps"]}

    def test_workflow_permissions_stay_read_only_and_jobs_add_none(self):
        self.assertEqual(self.workflow["permissions"], {"contents": "read"})
        for job in (self.lanes, self.gate):
            self.assertNotIn("permissions", job)
            self.assertNotIn("secrets", json.dumps(job))
            self.assertNotIn("environment", job)

    def test_both_jobs_feed_validate(self):
        needs = self.jobs["validate"]["needs"]
        self.assertIn(LANES_JOB, needs)
        self.assertIn(GATE_JOB, needs)
        self.assertEqual(self.gate["needs"], ["prepare_exact_image_matrix", LANES_JOB])
        self.assertNotIn("if", self.lanes)
        self.assertNotIn("if", self.gate)
        # HAMCP-437: the job output keeps its old name (policy-locks pins the matrix
        # literal) and carries only the strict-full rows.
        outputs = self.jobs["prepare_exact_image_matrix"]["outputs"]
        self.assertEqual(outputs["admission"], "${{ steps.support-window.outputs.strict_full }}")
        self.assertEqual(set(outputs), {"tier", "real_ha", "admission"})

    def test_lane_matrix_and_native_runner(self):
        self.assertEqual(self.lanes["strategy"]["matrix"],
                         "${{ fromJSON(needs.prepare_exact_image_matrix.outputs.admission) }}")
        self.assertIs(self.lanes["strategy"]["fail-fast"], False)
        self.assertEqual(self.lanes["runs-on"], "${{ matrix.runner || 'ubuntu-24.04' }}")
        self.assertIn("${{ matrix.state }}", self.lanes["name"])
        self.assertIn("${{ matrix.architecture }}", self.lanes["name"])

    def test_every_action_reference_is_pinned_by_commit(self):
        for job in (self.lanes, self.gate):
            for step in job["steps"]:
                if "uses" in step:
                    self.assertRegex(step["uses"], r"^actions/[a-z-]+@[0-9a-f]{40}$")

    def test_dormant_lane_runs_no_case_and_announces_its_reason(self):
        dormant = self.steps["Dormant lane, not executed"]
        self.assertEqual(dormant["if"], "matrix.state != 'active'")
        self.assertIn("::notice", dormant["run"])
        self.assertIn("LANE_DORMANT_REASON", dormant["run"])
        for name, step in self.steps.items():
            if name is None or "run" not in step or name in (
                    "Dormant lane, not executed", "Write section 5.1 acceptance manifest"):
                continue
            with self.subTest(step=name):
                self.assertIn("matrix.state == 'active'", step.get("if", ""))
        # HAMCP-437: 91_only is the only configuration; no step is gated on a retired one.
        for name, step in self.steps.items():
            with self.subTest(step=name):
                self.assertNotIn("85_only", step.get("if", ""))
                self.assertNotIn("side_by_side", step.get("if", ""))

    def test_manifest_written_and_uploaded_always(self):
        writer = self.steps["Write section 5.1 acceptance manifest"]
        self.assertEqual(writer["if"], "always()")
        self.assertIn("write-manifest", writer["run"])
        upload = self.steps["Upload section 5.1 acceptance manifest"]
        self.assertEqual(upload["if"], "always()")
        self.assertEqual(upload["with"]["name"],
                         "exact-image-admission-manifest-${{ matrix.configuration }}-${{ matrix.architecture }}")
        self.assertEqual(upload["with"]["if-no-files-found"], "error")
        download = next(s for s in self.gate["steps"] if s.get("name") == "Download every lane manifest")
        self.assertEqual(download["with"]["pattern"], "exact-image-admission-manifest-*")
        self.assertIs(download["with"]["merge-multiple"], True)
        cleanup = self.steps["Remove disposable exact-image admission environment"]
        self.assertIn("always()", cleanup["if"])

    def test_every_active_case_has_a_producer_in_the_lane(self):
        lane_text = yaml.safe_dump(self.lanes)
        # The typed and governed runners invoked by the lane write their own case files.
        runner_text = "".join((ROOT / path).read_text(encoding="utf-8") for path in (
            "scripts/exact_image_admission_91_typed.py", "scripts/exact_image_admission_91_governed.py"))
        for path in ("scripts/exact_image_admission_91_typed.py", "scripts/exact_image_admission_91_governed.py"):
            self.assertIn(path, lane_text)
        for case in LANES.CASES["91_only"]:
            with self.subTest(case=case):
                self.assertTrue(case in lane_text or case in runner_text, case)

    def test_lane_adds_no_publication_signing_or_push(self):
        lane_text = yaml.safe_dump({LANES_JOB: self.lanes, GATE_JOB: self.gate})
        for forbidden in ("docker push", "cosign", "attest", "gh release", "git tag", "git push", "--push",
                          "id-token", "packages: write", "secrets."):
            self.assertNotIn(forbidden, lane_text)
        self.assertIsNone(re.search(r"\$\{\{\s*secrets\.", lane_text))


if __name__ == "__main__":
    unittest.main()
