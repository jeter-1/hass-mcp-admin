from dataclasses import replace
import json
from pathlib import Path
import sys
import tempfile
import unittest



ROOT = Path(__file__).resolve().parents[1]
BETA = ROOT / "hass_mcp_engineering_beta"
sys.path[:0] = [str(BETA), str(ROOT)]

from ha_mcp_engineering import secret_paths as _hamcp288_secret_paths  # noqa: E402
from ha_mcp_engineering.audit import AuditLogger  # noqa: E402
from ha_mcp_engineering.configuration import Settings  # noqa: E402
from ha_mcp_engineering.routing import AuthenticatedMcpGateway  # noqa: E402
from tests.support.advertised_tool import advertised_tool  # noqa: E402
from ha_mcp_engineering.tools import (  # noqa: E402
    ENGINEERING_STATIC_TOOL_COUNT,
    get_registered_server,
    registered_tools,
)


SECRET = "synthetic-engineering-access-secret"


def settings(response_size_limit=60_000):
    return Settings(
        ha_url="http://supervisor/core",
        ha_token="synthetic-ha-token",
        access_secret=SECRET,
        port=8100,
        audit_path="audit.jsonl",
        rate_limit_per_minute=120,
        rate_limit_burst=25,
        destructive_services=frozenset(),
        response_size_limit=response_size_limit,
        upstream_dashboard_mcp_url=(
            "http://upstream:9583/synthetic-upstream-secret/mcp"
        ),
    )


class GenericReadAuditTests(unittest.IsolatedAsyncioTestCase):
    async def test_audit_distinguishes_the_failure_classes_of_a_native_read(self):
        # A read without an audit branch of its own keeps the tool's own code.
        cases = (
            ("invalid_request", "validation-audit"),
            ("unsupported_operation", "capability-audit"),
            ("entity_not_found", "entity-not-found-audit"),
            ("automation_not_found", "automation-not-found-audit"),
            ("resource_not_found", "resource-not-found-audit"),
            ("authentication_failure", "authentication-audit"),
            ("provider_unavailable", "connection-audit"),
            ("provider_timeout", "timeout-audit"),
            ("provider_error", "upstream-failure-audit"),
        )
        for error_code, request_id in cases:
            with self.subTest(error_code=error_code):
                async def app(_scope, _receive, send):
                    body = json.dumps(
                        {
                            "jsonrpc": "2.0",
                            "id": request_id,
                            "result": {
                                "content": [
                                    {
                                        "type": "text",
                                        "text": json.dumps(
                                            {
                                                "success": False,
                                                "operation": "get_history",
                                                "error_code": error_code,
                                                "message": (
                                                    f"safe response {SECRET}"
                                                ),
                                            }
                                        ),
                                    }
                                ],
                                "isError": False,
                            },
                        }
                    ).encode()
                    await send(
                        {
                            "type": "http.response.start",
                            "status": 200,
                            "headers": [
                                (b"content-type", b"application/json")
                            ],
                        }
                    )
                    await send(
                        {
                            "type": "http.response.body",
                            "body": body,
                            "more_body": False,
                        }
                    )

                with tempfile.TemporaryDirectory() as directory:
                    audit_path = Path(directory) / "audit.jsonl"
                    configured = replace(
                        settings(), audit_path=str(audit_path)
                    )
                    routed = AuthenticatedMcpGateway(
                        app,
                        configured,
                        AuditLogger(str(audit_path), SECRET),
                    )
                    request = {
                        "jsonrpc": "2.0",
                        "id": request_id,
                        "method": "tools/call",
                        "params": {
                            "name": "get_history",
                            "arguments": {"entity_id": "sun.sun"},
                        },
                    }
                    delivered = False

                    async def receive():
                        nonlocal delivered
                        if delivered:
                            return {"type": "http.disconnect"}
                        delivered = True
                        return {
                            "type": "http.request",
                            "body": json.dumps(request).encode(),
                            "more_body": False,
                        }

                    async def send(_message):
                        return None

                    with advertised_tool("get_history", "entity_id"):
                        await routed(
                            {
                                "type": "http",
                                "method": "POST",
                                "path": f"/{SECRET}/mcp",
                                "raw_path": f"/{SECRET}/mcp".encode(),
                                "headers": [
                                    (b"host", b"127.0.0.1:8100"),
                                    (b"content-type", b"application/json"),
                                    (
                                        b"x-request-id",
                                        request_id.encode(),
                                    ),
                                ],
                                "client": ("127.0.0.1", 1),
                            },
                            receive,
                            send,
                        )
                    serialized = audit_path.read_text(encoding="utf-8")
                    record = json.loads(serialized.splitlines()[-1])

                self.assertEqual(record["tool_name"], "get_history")
                self.assertEqual(record["result_status"], "failure")
                self.assertEqual(record["error_code"], error_code)
                self.assertEqual(
                    record["parameters"]["argument_fields"],
                    ["entity_id"],
                )
                self.assertNotIn(SECRET, serialized)


class CatalogAndAcceptanceTests(unittest.TestCase):
    def test_engineering_catalog_is_52_without_upstream_discovery(self):
        self.assertEqual(ENGINEERING_STATIC_TOOL_COUNT, 116)  # HAMCP-860: + native ha_get_app; HAMCP-690: - run_held_read_canary; HAMCP-644: + create_config_entry_reload_plan; HAMCP-229 + HAMCP-290 + HAMCP-134: + reliability batch, marketplace inventory, security metadata; HAMCP-297: + device configuration; HAMCP-231: + thread/matter topology; HAMCP-476: + automation run counts; HAMCP-501 W6: + native ha_search; HAMCP-519: + helper settings; HAMCP-547: + statistics, state runs; HAMCP-445 + HAMCP-591: + scenes, labels, categories, groups, helpers, dashboard resources, assistant exposure; HAMCP-591: + zone list, to-do list list, system health, overview; HAMCP-592 PR-5: + script config; HAMCP-600: + list_assistant_exposure; HAMCP-645: + 8 native reads (config entries, repairs, dead entities, config flows, persons, to-do items, scene config, calendar events); HAMCP-640: + ha_get_skill_guide (native skill library); HAMCP-621: + list_themes
        self.assertEqual(
            len(registered_tools(get_registered_server()).values()),
            ENGINEERING_STATIC_TOOL_COUNT,
        )

    def test_exact_image_acceptance_is_committed_to_ci(self):
        workflow = (ROOT / ".github" / "workflows" / "ci.yml").read_text(
            encoding="utf-8"
        )
        acceptance = (
            ROOT / "scripts" / "exact_image_read_gateway_acceptance.py"
        ).read_text(encoding="utf-8")
        self.assertEqual(
            ENGINEERING_STATIC_TOOL_COUNT,
            len(registered_tools(get_registered_server()).values()),
        )
        self.assertIn(
            "EXPECTED_ENGINEERING_BASELINE_COUNT = "
            "ENGINEERING_STATIC_TOOL_COUNT",
            acceptance,
        )
        self.assertIn(
            "len(base_names) == EXPECTED_ENGINEERING_BASELINE_COUNT",
            acceptance,
        )
        # HAMCP-437: the exact-image-read-gateway job is retired; the gateway
        # acceptance now runs in the strict-full lane on ha_mcp.current.
        self.assertNotIn("exact-image-read-gateway:", workflow)
        job = workflow.split("\n  exact-image-admission-lanes:\n", 1)[1].split(
            "\n  exact-image-admission-manifest-gate:\n", 1
        )[0]
        self.assertIn(
            'python scripts/support_window.py --github-output "$GITHUB_OUTPUT"',
            workflow,
        )
        self.assertIn(
            "fromJSON(needs.prepare_exact_image_matrix.outputs.admission)",
            job,
        )
        self.assertIn("fake_ha_read_gateway_contract_server.py", job)
        self.assertIn("exact_image_read_gateway_acceptance.py", job)
        self.assertIn("--engineering-endpoint", job)
        # HAMCP-899: the lane starts no second MCP server and names none.
        for gone in ("--upstream", "--configured-upstream", "ha-mcp:", "18086"):
            self.assertNotIn(gone, job)
        self.assertNotIn("inspect_upstream", acceptance)
        self.assertIn("runners.refused_undispatched(", acceptance)
        self.assertIn('"ha_get_logs" not in names', acceptance)
        self.assertIn('"ha_call_service" not in names', acceptance)
        # HAMCP-501 W6: the partial search runs through native ha_search.
        self.assertIn("async def inspect_native_search(", acceptance)
        self.assertIn("native_search = await inspect_native_search(", acceptance)
        self.assertIn('"native_search": native_search', acceptance)
        self.assertIn('partial_data.get("partial") is True', acceptance)
        self.assertIn('item.get("entity_id") == "automation.gateway_fixture"', acceptance)
        # HAMCP-537 D-5: no configuration mount in the harness, so the
        # source fails, the disclosure is absent and never a warning.
        self.assertIn('["not_searched", "automation", "body_source_failed"]', acceptance)
        self.assertIn('"config_bodies" not in metadata', acceptance)
        self.assertIn('"files_as_saved" not in json.dumps(metadata.get("warning_codes"))', acceptance)
        self.assertIn('routing_after.get("partial_results", 0)', acceptance)
        for metric_name in (
            "requests_by_provider",
            "successful_requests_by_provider",
            "failures_by_provider",
            "fallback_attempts",
            "fallback_successes",
            "prohibited_fallback_attempts",
        ):
            self.assertIn(f'"{metric_name}"', acceptance)
        self.assertIn('record.get("tool_name") == "ha_search"', acceptance)
        self.assertIn('record.get("result_status") == expected_status', acceptance)
        self.assertIn('("partial", "partial", None)', acceptance)
        fixture = (
            ROOT / "scripts" / "fake_ha_read_gateway_contract_server.py"
        ).read_text(encoding="utf-8")
        self.assertIn("automation.gateway_fixture_unreadable", fixture)
        self.assertNotIn("--upstream-version", fixture)
        # HAMCP-437: the disconnect and readmission lane retired with the job.
        self.assertNotIn("exact_image_readmission_acceptance.py", workflow)

    def test_the_application_never_starts_the_read_gateway(self):
        # HAMCP-897: no start configures, reconciles or supervises it.
        application = (
            BETA / "ha_mcp_engineering" / "application.py"
        ).read_text(encoding="utf-8")
        for name in (
            "UPSTREAM_READ_GATEWAY",
            "upstream_read_gateway",
            "UPSTREAM_DASHBOARD",
        ):
            self.assertNotIn(name, application)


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
