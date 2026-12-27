"""HAMCP-700: native ``ha_search`` names only the data providers a call reached.

``data_providers`` used to be a fixed list that named ``upstream_read_gateway``,
which native search has not used since D26 (HAMCP-643), and every reply also
said ``untrusted_upstream_content: True``. Each reply now names, in the
closed order ``("direct_ha_api", "mounted_configuration")``:

- ``direct_ha_api`` once the request's ``CoreReadSession`` is opened;
- ``mounted_configuration`` once the configuration files read (automations,
  scripts) or the stored-options read (helpers) is started.

A refusal names what the call reached before it was refused; the audit's
analysis summary carries the same list. The catalog row names the closed set
(J11, D16). Everything is synthetic and offline.
"""

from __future__ import annotations

import json
from pathlib import Path
import sys
from types import MappingProxyType
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "hass_mcp_engineering_beta"), str(ROOT), str(ROOT / "tests")]

from tests import test_hamcp481_native_search_engine as w3  # noqa: E402
from tests import test_hamcp501_native_search_cutover as w6  # noqa: E402
from ha_mcp_engineering.capabilities import BETA_NATIVE_CAPABILITIES, CAPABILITY_PROVIDER_MATRIX  # noqa: E402
from ha_mcp_engineering.errors import ErrorCode, HomeAssistantApiError  # noqa: E402
from ha_mcp_engineering.native_reads.options_reader import OptionsRead  # noqa: E402
from ha_mcp_engineering.search import core_contracts as c, engine  # noqa: E402
from ha_mcp_engineering.search.reply import SearchError  # noqa: E402
from ha_mcp_engineering.tools import search as search_module  # noqa: E402
from tests.support.retired_2_21 import lift_last_retirements_for_module


def setUpModule():
    # These tests cover the gateway class, which stays until HAMCP-652 deletes it.
    lift_last_retirements_for_module()

CORE = ["direct_ha_api"]
BOTH = ["direct_ha_api", "mounted_configuration"]
OPTIONS = OptionsRead("read", None, 5, 0.0, "synthetic", MappingProxyType({}), 0)


class ClosedSetTests(unittest.TestCase):
    def test_the_closed_set_has_no_upstream_provider(self):
        self.assertEqual(engine.DATA_PROVIDERS, ("direct_ha_api", "mounted_configuration"))
        self.assertIs(search_module.DATA_PROVIDERS, engine.DATA_PROVIDERS)

    def test_the_catalog_row_names_the_closed_set(self):
        (row,) = [item for item in BETA_NATIVE_CAPABILITIES if item["tool"] == "ha_search"]
        self.assertEqual(row["data_providers"], list(engine.DATA_PROVIDERS))

    def test_the_matrix_row_describes_no_sub_call(self):
        # J11 (D16): the ha_search matrix text describes the native reads, not
        # the retired 9.2.0 sub-call route.
        (row,) = [item for item in CAPABILITY_PROVIDER_MATRIX if item["tool"] == "ha_search"]
        text = json.dumps(row).lower()
        for stale in ("sub-call", "subcall", "row 25", "upstream_read_gateway"):
            self.assertNotIn(stale, text)
        self.assertEqual(row["completeness"], "partial_with_reasons_when_source_unavailable_or_budget_spent")
        self.assertIn(".storage/core.config_entries", row["security_justification"])

    def test_the_audit_parameters_name_only_the_closed_set(self):
        self.assertEqual(search_module.audit_parameters({"query": "kitchen"})["data_providers"],
                         list(engine.DATA_PROVIDERS))


class EngineAttributionTests(w3.World):
    """``engine.search`` fills ``report["data_providers"]`` on every exit."""

    def setUp(self):
        super().setUp()
        self.options_reader = lambda: OPTIONS

    async def providers(self, **arguments):
        await self.go(**arguments)
        return self.report["data_providers"]

    async def test_each_search_names_only_what_it_reached(self):
        cases = (
            ({"query": "kitchen", "domain_filter": "light"}, CORE),
            ({"query": "kitchen", "search_types": ["scene"]}, CORE),
            ({"query": "kitchen", "search_types": ["dashboard"]}, CORE),
            ({"query": "kitchen", "search_types": ["automation"]}, BOTH),
            ({"query": "kitchen", "search_types": ["script"]}, BOTH),
            ({"query": "kitchen", "search_types": ["helper"]}, BOTH),
            ({"query": "kitchen"}, BOTH),
        )
        for arguments, expected in cases:
            with self.subTest(arguments=arguments):
                self.assertEqual(await self.providers(**arguments), expected)

    async def test_no_reader_is_no_mount(self):
        self.files = w3.NO_READER
        self.options_reader = None
        for types in (["automation"], ["script"], ["helper"], ["automation", "helper"]):
            with self.subTest(types=types):
                self.assertEqual(await self.providers(query="kitchen", search_types=types), CORE)

    async def test_the_options_read_alone_names_the_mount(self):
        self.files = w3.NO_READER
        self.assertEqual(await self.providers(query="kitchen", search_types=["helper"]), BOTH)
        self.assertEqual(self.config_reads, 0)

    async def test_the_files_read_alone_names_the_mount(self):
        self.options_reader = None
        self.assertEqual(await self.providers(query="kitchen", search_types=["automation"]), BOTH)
        self.assertEqual(self.config_reads, 1)

    async def test_a_failed_mount_read_still_names_the_mount(self):
        def broken():
            raise OSError("synthetic")

        self.files = broken
        self.options_reader = broken
        self.assertEqual(await self.providers(query="kitchen", search_types=["automation", "helper"]), BOTH)

    async def test_a_refused_session_names_nothing(self):
        def refuse(reads):
            raise c.CoreReadError("authority_unavailable")

        self.factory = refuse
        with self.assertRaises(SearchError) as error:
            await self.search({"query": "kitchen"})
        self.assertEqual(error.exception.details["source"], "core_authority")
        self.assertEqual(self.report["data_providers"], [])

    async def test_a_failed_core_read_names_core_only(self):
        self.values["states"] = HomeAssistantApiError("synthetic states failure")
        with self.assertRaises(SearchError):
            await self.search({"query": "kitchen"})
        self.assertEqual(self.report["data_providers"], CORE)
        self.assertEqual(self.config_reads, 0)

    async def test_a_refused_argument_names_nothing(self):
        with self.assertRaises(SearchError):
            await self.search({"query": "kitchen", "limit": 0})
        self.assertNotIn("data_providers", self.report)
        self.assertEqual(self.reads, [])


class ToolAttributionTests(w6.NativeBase):
    """Through the registered tool: the reply's metadata carries the list."""

    async def test_the_reply_names_what_the_call_reached(self):
        for arguments, expected in (({"query": "kitchen", "domain_filter": "light"}, CORE),
                                    ({"query": "kitchen", "search_types": ["scene"]}, CORE),
                                    ({"query": "kitchen", "search_types": ["helper"]}, BOTH),
                                    ({"query": "kitchen"}, BOTH)):
            with self.subTest(arguments=arguments):
                await self.ok(**arguments)
                self.assertEqual(self.metadata["data_providers"], expected)
                self.assertNotIn("upstream_read_gateway", json.dumps(self.metadata))
                self.assertNotIn("untrusted_upstream_content", self.metadata)
                # 2.17 keeps the key; dropping it is 2.18 cleanup (HAMCP-700 ruling).
                self.assertEqual(self.metadata["subcall_route"], "not_admitted")

    async def test_a_refusal_names_what_it_reached(self):
        result = await self.refused_call(ErrorCode.VALIDATION_FAILURE, query="kitchen", limit=0)
        self.assertEqual(result["metadata"]["data_providers"], [])
        with patch.object(search_module, "native_search_policy_allows_read", return_value=False):
            result = await self.refused_call(ErrorCode.PROVIDER_PROHIBITED, query="kitchen")
        self.assertEqual(result["metadata"]["data_providers"], [])
        with patch.multiple(search_module.SEARCH, session_factory=None):
            result = await self.refused_call(ErrorCode.PROVIDER_UNAVAILABLE, query="kitchen")
        self.assertEqual(result["metadata"]["data_providers"], [])
        self.values["states"] = HomeAssistantApiError("synthetic states failure")
        result = await self.refused_call(ErrorCode.PROVIDER_UNAVAILABLE, query="kitchen")
        self.assertEqual(result["metadata"]["data_providers"], CORE)
        self.assertNotIn("untrusted_upstream_content", result["metadata"])


class AuditAttributionTests(w6.NativeBase):
    """The routed audit record's analysis summary names the same list."""

    # Borrowed, not inherited, so RoutedTests' own tests are not run twice.
    lease = w6.RoutedTests.lease
    post = w6.RoutedTests.post

    async def test_the_audit_names_what_the_call_reached(self):
        for arguments, expected in (({"query": "kitchen", "search_types": ["scene"]}, CORE),
                                    ({"query": "kitchen", "search_types": ["automation"]}, BOTH)):
            with self.subTest(arguments=arguments):
                result, _, record, _ = await self.post(arguments)
                self.assertIs(result["success"], True, result)
                self.assertEqual(result["metadata"]["data_providers"], expected)
                self.assertEqual(record["analysis_summary"]["data_providers"], expected)

    async def test_a_refusal_audits_what_the_reply_names(self):
        # Cursor r1 HAMCP700-R1: the audit summary matches the reply on every
        # exit that enters ha_search, not only on success.
        arguments = {"query": "kitchen", "search_types": ["automation"]}
        states, self.values["states"] = self.values["states"], HomeAssistantApiError("synthetic states failure")
        result, _, record, _ = await self.post(arguments)
        self.assertIs(result["success"], False, result)
        self.assertEqual(result["metadata"]["data_providers"], CORE)
        self.assertEqual(record["analysis_summary"]["data_providers"], CORE)
        self.values["states"] = states
        for patcher in (patch.object(search_module, "native_search_policy_allows_read", return_value=False),
                        patch.multiple(search_module.SEARCH, session_factory=None)):
            with self.subTest(patcher=patcher), patcher:
                result, _, record, _ = await self.post(arguments)
                self.assertIs(result["success"], False, result)
                self.assertEqual(result["metadata"]["data_providers"], [])
                self.assertEqual(record["analysis_summary"]["data_providers"], [])



if __name__ == "__main__":
    unittest.main()
