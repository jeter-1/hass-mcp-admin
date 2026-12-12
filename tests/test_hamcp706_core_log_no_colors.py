"""HAMCP-706: get_core_log_history asks Supervisor to strip ANSI colour codes.

The beta.20 read sweep found ANSI escape codes in get_core_log_history text.
Supervisor strips them only when the request carries the bare ``no_colors``
query key (api/host.py ``advanced_logs_handler``: ``if "no_colors" in
request.query``; the same line in the exact 2026.09.1 fragment under
tests/fixtures/supervisor_core_logs_2026_09_1 and in Supervisor 2026.12.0
api/host.py:364). The read keeps its one fixed route: the only change is that
query key, pinned here so any other path or query fails.

Synthetic fixtures only; no Home Assistant or Supervisor is contacted.
"""

from pathlib import Path
import re
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "hass_mcp_engineering_beta"))

from ha_mcp_engineering.clients.paths import ROUTE_TEMPLATES  # noqa: E402
from ha_mcp_engineering.providers import core_logs as provider_module  # noqa: E402
from tests import test_core_log_history as reader_tests  # noqa: E402
from tests import test_core_log_supervisor_contract as contract_tests  # noqa: E402

# Supervisor 2026.12.0 supervisor/utils/systemd_journal.py:17, the pattern its
# no_colors formatter removes. Copied as data; this test runs no Supervisor code
# beyond the hashed handler fragments the contract fixture already holds.
SUPERVISOR_ANSI_CSI_COLORS = re.compile(r"\x1B\[[0-9;]*m")
COLOURED = "\x1b[31m2026-08-01 ERROR synthetic coloured event\x1b[0m"


class TheReadSendsOnlyNoColors(unittest.IsolatedAsyncioTestCase):
    result = reader_tests.CoreLogHistoryTests.result

    async def asyncSetUp(self):
        await reader_tests.CoreLogHistoryTests.asyncSetUp(self)
        self.requests = []
        response = self.response

        async def record(request):
            self.requests.append((request.method, request.path, request.query_string,
                                  sorted(request.query)))
            return reader_tests.web.Response(status=response.status, body=response.body,
                                             headers=dict(response.headers))
        self.handler = record

    async def asyncTearDown(self):
        await reader_tests.CoreLogHistoryTests.asyncTearDown(self)

    async def test_one_get_on_the_fixed_route_with_only_no_colors(self):
        result = await self.result(limit=20, offset=100)
        self.assertTrue(result["success"])
        self.assertEqual(self.requests, [("GET", "/core/logs", "no_colors", ["no_colors"])])

    def test_the_route_and_query_are_fixed_source_text(self):
        self.assertEqual(provider_module.QUERY, "no_colors")
        self.assertTrue(provider_module.SUPERVISOR_URL.endswith("/core/logs"))
        self.assertIn("/core/logs", ROUTE_TEMPLATES)


class SupervisorStripsTheColours(unittest.IsolatedAsyncioTestCase):
    result = reader_tests.CoreLogHistoryTests.result

    async def asyncSetUp(self):
        await contract_tests.SupervisorCoreLogContractTests.asyncSetUp(self)
        self.no_colors_seen = []

        async def decode(response, formatter, no_colors):
            self.no_colors_seen.append(no_colors)
            text = SUPERVISOR_ANSI_CSI_COLORS.sub("", COLOURED) if no_colors else COLOURED
            yield "synthetic-cursor", text

        self.ns["journal_logs_reader"] = decode

    async def asyncTearDown(self):
        await contract_tests.SupervisorCoreLogContractTests.asyncTearDown(self)

    async def test_the_exact_handler_receives_no_colors_and_the_reply_has_no_escape(self):
        result = await self.result(limit=20, offset=0)
        self.assertTrue(result["success"])
        self.assertEqual(self.no_colors_seen, [True])
        self.assertEqual(result["data"]["log"], "2026-08-01 ERROR synthetic coloured event\n")
        self.assertNotIn("\x1b", result["data"]["log"])

    async def test_the_journal_selection_is_unchanged(self):
        await self.result(limit=20, offset=100)
        self.assertEqual(self.journal_calls, [{
            "params": {"SYSLOG_IDENTIFIER": "homeassistant"},
            "range_header": "entries=:-119:20", "accept": "journal",
        }])


if __name__ == "__main__":
    unittest.main()
