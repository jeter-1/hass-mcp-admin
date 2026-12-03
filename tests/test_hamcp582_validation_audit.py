"""HAMCP-582 (2.14.0 Q-H): a refusal with several validation errors is audited value-free.

The pinned SDK reports one schema failure as "1 validation error for <model>"
and several as "N validation errors for <model>". The gateway classified only
the singular wording as invalid_request; the plural fell through to
internal_server_error, which skips the value-free audit shape, so the raw
caller arguments reached the audit record. Each case below has more than one
validation error and carries a marker that must not reach the audit.
"""

import json
from pathlib import Path
import tempfile
import unittest

from mcp.server.fastmcp import FastMCP
from tests.same_thread_asgi_client import SameThreadAsgiTestClient
from tests.support.process_isolation import restore_after_class
from tests.test_rc2dev8_prevalidation_enforcement import SECRET, _parse_sse, _settings

from ha_mcp_engineering.audit import AuditLogger  # noqa: E402
from ha_mcp_engineering.routing import AuthenticatedMcpGateway, _mcp_error_code  # noqa: E402
from ha_mcp_engineering.tools import registered_tools  # noqa: E402
from ha_mcp_engineering.tools.registry import get_registered_server  # noqa: E402

MARKER = "hamcp582-multi-error-value-must-not-enter-audit"


def _tool_result(text: str) -> dict:
    return {"jsonrpc": "2.0", "id": 1,
            "result": {"isError": True, "content": [{"type": "text", "text": text}]}}


class ValidationWordingTests(unittest.TestCase):
    def test_singular_and_plural_wordings_are_invalid_requests(self):
        for text in ("Error executing tool get_entity: 1 validation error for get_entityArguments",
                     "Error executing tool get_entity: 3 validation errors for get_entityArguments",
                     "Unknown tool: synthetic_absent"):
            with self.subTest(text=text):
                self.assertEqual(_mcp_error_code(_tool_result(text)), "invalid_request")

    def test_other_tool_errors_stay_internal(self):
        for text in ("synthetic bounded handler failure", "validation errors", "validation error"):
            with self.subTest(text=text):
                self.assertEqual(_mcp_error_code(_tool_result(text)), "internal_server_error")


class MultiErrorAuditTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        restore_after_class(cls)
        cls.directory = tempfile.TemporaryDirectory()
        cls.audit_path = Path(cls.directory.name) / "audit.jsonl"
        server = FastMCP("hamcp582-validation-audit", host="127.0.0.1", port=8100,
                         streamable_http_path="/mcp", stateless_http=True)
        for tool in registered_tools(get_registered_server()).values():
            server.tool(name=tool.name, description=tool.description,
                        annotations=tool.annotations)(tool.fn)
        gateway = AuthenticatedMcpGateway(server.streamable_http_app(), _settings(cls.audit_path),
                                          AuditLogger(str(cls.audit_path), SECRET))
        cls.client_context = SameThreadAsgiTestClient(gateway, lifespan_app=gateway.app,
                                                      base_url="http://127.0.0.1:8100")
        cls.client = cls.client_context.__enter__()

    @classmethod
    def tearDownClass(cls):
        cls.client_context.__exit__(None, None, None)
        cls.directory.cleanup()

    def refused(self, tool_name: str, arguments: dict, request_id: str) -> tuple[str, dict]:
        response = self.client.post(
            f"/{SECRET}/mcp",
            json={"jsonrpc": "2.0", "id": request_id, "method": "tools/call",
                  "params": {"name": tool_name, "arguments": arguments}},
            headers={"accept": "application/json, text/event-stream",
                     "content-type": "application/json", "x-request-id": request_id},
        )
        self.assertEqual(response.status_code, 200)
        self.assertTrue(_parse_sse(response)["result"]["isError"])
        records = [json.loads(row) for row in self.audit_path.read_text(encoding="utf-8").splitlines()]
        audit = next(record for record in reversed(records) if record.get("request_id") == request_id)
        return response.text.lower(), audit

    def assert_value_free(self, tool_name: str, arguments: dict, fields: list[str], request_id: str):
        text, audit = self.refused(tool_name, arguments, request_id)
        # Each case has more than one error, so the SDK uses the plural.
        self.assertIn("validation errors for", text)
        self.assertEqual(audit["result_status"], "failure")
        self.assertEqual(audit["error_code"], "invalid_request")
        self.assertEqual(audit["parameters"], {"validation": "rejected", "argument_fields": fields})
        self.assertEqual(audit["ha_endpoint_categories"], [])
        self.assertNotIn(MARKER, json.dumps(audit))

    def test_get_entity_with_a_dict_entity_id(self):
        self.assert_value_free("get_entity", {"entity_id": {"nested": MARKER}}, ["entity_id"],
                               "hamcp582-multi-error-entity-id")

    def test_get_entity_with_a_bad_fields_value(self):
        self.assert_value_free("get_entity", {"entity_id": "light.synthetic", "fields": {"nested": MARKER}},
                               ["entity_id", "fields"], "hamcp582-multi-error-fields")

    def test_search_entities_with_two_bad_fields(self):
        self.assert_value_free("search_entities", {"query": {"nested": MARKER}, "domain": [MARKER]},
                               ["domain", "query"], "hamcp582-multi-error-search")


if __name__ == "__main__":
    unittest.main()
