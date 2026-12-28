from contextlib import ExitStack, redirect_stderr
import importlib.util
import io
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch


ROOT = Path(__file__).resolve().parents[1]
BETA = ROOT / "hass_mcp_engineering_beta"
sys.path.insert(0, str(BETA))

from ha_mcp_engineering import secret_paths as _hamcp288_secret_paths  # noqa: E402
from ha_mcp_engineering.errors import ErrorCode, GovernanceError  # noqa: E402
from ha_mcp_engineering.governance.runtime import GovernanceRuntime  # noqa: E402


from ha_mcp_engineering import application
from tests import test_beta24_pre_rc_hardening as gateway_fixtures


ACCEPTANCE_PATH = ROOT / "scripts" / "exact_image_read_gateway_acceptance.py"
acceptance_spec = importlib.util.spec_from_file_location(
    "exact_image_read_gateway_acceptance_test_module",
    ACCEPTANCE_PATH,
)
acceptance = importlib.util.module_from_spec(acceptance_spec)
assert acceptance_spec.loader is not None
acceptance_spec.loader.exec_module(acceptance)


def application_gateway(runtime):
    """Exercise the real composition callback without configuring live clients.

    HAMCP-358 (11): ``create_application`` configures process-wide state and
    this helper does not restore it. No test in this module calls the
    helper, so the module has no restore of its own; each caller restores
    first with ``preserve_create_application_state`` (HAMCP-362), as
    ``tests/test_f3_readiness.py`` and ``tests/test_f3_runtime_integration.py`` do.
    """
    app = gateway_fixtures.RecordingApp()
    with ExitStack() as stack:
        for name in (
            'CORE_READMISSION',
            'GOVERNANCE',
            'DEPENDENCY_ANALYSIS', 'RELIABILITY_ANALYSIS', 'CHANGE_IMPACT_ANALYSIS',
            'CONFIGURATION_INTEGRITY_ANALYSIS', 'INCIDENT_CORRELATION',
            'HANDOFF_GENERATION', 'FAN_OPERATIONS',
            'POWER_OPERATIONS', 'HELPER_VALUE_OPERATIONS', 'HEALTH',  # + HAMCP-311
            'DEVICE_CONFIGURATION_OPERATIONS',  # + HAMCP-297
        ):
            stack.enter_context(patch.object(application, name))
        stack.enter_context(patch('ha_mcp_engineering.audit_baseline.capture_runtime.AUTOMATION_BASELINE_CAPTURE'))
        stack.enter_context(patch('ha_mcp_engineering.integration_inspection.runtime.INTEGRATION_INSPECTION'))
        server = stack.enter_context(patch.object(application, 'get_registered_server'))
        server.return_value.streamable_http_app.return_value = app
        governance = application.GOVERNANCE
        governance.require.return_value.f3_runtime = runtime
        governance.restricted = False  # HAMCP-879
        governance.readiness_state.side_effect = lambda: (
            GovernanceRuntime.readiness_state(governance)
        )
        gateway = application.create_application(gateway_fixtures.settings(
            'unused', audit_enabled=False, rate_limit_burst=10000,
            upstream_dashboard_mcp_url='http://127.0.0.1:18086/synthetic-only/mcp',
        ))
    # The composition's late-bound facade remains replaced only for each call.
    gateway._test_governance = governance
    return gateway, app


class ExactImageDiagnosticTests(unittest.TestCase):
    def test_catalog_failure_diagnostics_are_bounded_and_whitelisted(self):
        secret = "synthetic-secret-that-must-not-be-emitted"
        diagnostics = acceptance._bounded_catalog_diagnostics(
            {
                "data": {
                    "upstream_read_gateway": {
                        "status": "unavailable", "credential_material": secret,
                    },
                    "delegated_tools": {"status": "retired"},
                    "upstream_dashboard": secret,
                }
            },
            expected_names={"native", "ha_search"},
            observed_names={"native", "ha_get_state"},
            readiness={"ready": True, "http_status": 200},
        )
        encoded = json.dumps(diagnostics, sort_keys=True)

        self.assertEqual(diagnostics["missing_expected_tools"], ["ha_search"])
        self.assertEqual(diagnostics["unexpected_tools"], ["ha_get_state"])
        self.assertEqual(
            diagnostics["ha_mcp_health_status"],
            {
                "upstream_dashboard": None,
                "upstream_read_gateway": "unavailable",
                "delegated_tools": "retired",
            },
        )
        self.assertNotIn(secret, encoded)
        self.assertNotIn("credential_material", encoded)

    def test_exception_group_writes_bounded_failure_artifact(self):
        async def fail(_args):
            raise ExceptionGroup(
                "transport wrapper",
                [
                    RuntimeError("synthetic-sensitive-value"),
                    acceptance.AcceptanceFailure(
                        "An exact matched reviewed read is missing.",
                        diagnostics={
                            "missing_expected_tools": ["ha_get_state"],
                            "upstream_read_gateway": {
                                "reconciliation_status": "waiting",
                            },
                        },
                    ),
                ],
            )

        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory) / "result.json"
            argv = [
                "exact_image_read_gateway_acceptance.py",
                "--upstream-endpoint",
                "http://127.0.0.1:18086/synthetic/mcp",
                "--configured-upstream-endpoint",
                "http://abcdef12-ha-mcp:18086/synthetic/mcp",
                "--expected-upstream-version",
                "7.14.1",
                "--engineering-endpoint",
                "http://127.0.0.1:18100/synthetic/mcp",
                "--fixture-stats-url",
                "http://127.0.0.1:18123/__fixture__/stats",
                "--ha-url",
                "http://127.0.0.1:18123",
                "--ha-token",
                "synthetic-read-gateway-token",
                "--output",
                str(output),
            ]
            with patch.object(acceptance, "run", side_effect=fail), patch.object(
                sys,
                "argv",
                argv,
            ), redirect_stderr(io.StringIO()):
                with self.assertRaises(SystemExit):
                    acceptance.main()
            result = json.loads(output.read_text(encoding="utf-8"))

        self.assertEqual(result["result"], "FAIL")
        self.assertEqual(
            result["failure"]["category"],
            "acceptance_failure",
        )
        self.assertIn(
            "AcceptanceFailure",
            result["failure"]["exception_types"],
        )
        self.assertEqual(
            result["diagnostics"]["missing_expected_tools"],
            ["ha_get_state"],
        )
        self.assertNotIn(
            "synthetic-sensitive-value",
            json.dumps(result, sort_keys=True),
        )

    def test_governance_failure_artifact_includes_only_bounded_error_code(self):
        result = acceptance._bounded_failure_result(
            GovernanceError(
                ErrorCode.APPROVAL_SEQUENCE_FAILURE,
                details={"resource_id": "must-not-be-exported"},
            )
        )

        self.assertEqual(result["result"], "FAIL")
        self.assertEqual(
            result["failure"]["category"],
            "acceptance_execution_failure",
        )
        self.assertEqual(
            result["failure"]["error_code"],
            "approval_sequence_failure",
        )
        self.assertEqual(result["diagnostics"], {})
        self.assertNotIn("must-not-be-exported", json.dumps(result))

    def test_ci_waits_for_ready_200_and_always_uploads_result(self):
        # HAMCP-437 retired the exact-image read-gateway job; the strict-full
        # admission job now starts Engineering and carries the read gateway case.
        import ast
        import yaml

        workflow = yaml.safe_load(
            (ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")
        )
        steps = {
            step["name"]: step
            for step in workflow["jobs"]["exact-image-admission-lanes"]["steps"]
            if "name" in step
        }
        engineering_start = steps["Case strict-full exact admission"]["run"]
        self.assertIn("exact_image_admission_91_runners.py start-engineering", engineering_start)
        self.assertIn("--mcp-port 18100", engineering_start)
        # start-engineering accepts only /ready 200 before any case runs.
        runners = (ROOT / "scripts" / "exact_image_admission_91_runners.py").read_text(
            encoding="utf-8"
        )
        tree = ast.parse(runners)
        (start,) = [
            node for node in tree.body
            if isinstance(node, ast.FunctionDef) and node.name == "command_start_engineering"
        ]
        start_source = ast.get_source_segment(runners, start)
        self.assertIn('/ready", lambda status: status == 200, 120)', start_source)
        self.assertIn('"engineering_not_ready"', start_source)
        self.assertNotIn("!= 000", start_source)
        manifest = steps["Write section 5.1 acceptance manifest"]
        manifest_upload = steps["Upload section 5.1 acceptance manifest"]
        self.assertEqual(manifest["if"], "always()")
        self.assertEqual(manifest_upload["if"], "always()")
        self.assertEqual(manifest_upload["with"]["if-no-files-found"], "error")
        self.assertTrue(
            steps["Upload bounded admission case results"]["if"].startswith("always()")
        )


def tearDownModule():
    # HAMCP-288: create_application installs the process-wide secret-path
    # redaction; reset it so this module's synthetic upstream URL does not
    # redact another module's data in the same test process.
    _hamcp288_secret_paths.reset()
    # HAMCP-726: and the process-wide known-secret set it installs.
    from ha_mcp_engineering import secret_set as _hamcp726_secret_set

    _hamcp726_secret_set.reset()


if __name__ == "__main__":
    unittest.main()
