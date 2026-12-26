"""HAMCP-319 Phase 2 section 8.1 item 1: useful results without a redirect.

Design docs/HAMCP_319_PHASE2_DESIGN.md section 8.1 item 1 named an 8.5.0 and a
9.1.0 test. HAMCP-437 retired the 8.5.0 one (8.5.0 admission) and moved the
9.1.0 one to 9.2.0, the admitted release, which shares the strict selector:

* ``test_920_no_redirect_useful_strict_full``: a 9.2.0 peer that answers
  without a redirect, on a ``strict_full`` value, returns useful results on
  every remaining ha-mcp client: a delegated read and a governed dashboard
  list and get.

HAMCP-638 moved typed power, fan and helper controls to the native Core
provider, which has no ha-mcp transport. The typed-power case that used to sit
here (a 9.2.0 peer serving a verified readback) went with that mechanism; the
native verified-readback success is covered by test_native_control_provider and
test_hamcp319_typed_writes.

Every operation runs over the production no-redirect HTTP transport (real
``streamable_http`` client, real ``NoRedirectBinding`` hooks, real catalog
admission) against the loopback ``RedirectPeer`` serving the reviewed runtime
catalog of the exact release. The peer never redirects here; each case proves
that the no-redirect guard costs no useful behavior: no binding latches, no
response hook sees a 3xx, the redirect destination is never contacted, and no
synthetic URL canary reaches a result.

Upstream response shapes come from committed fixtures only:

* Delegated read: tests/fixtures/ha_mcp_9_1_0/config/responses.json
  ``/success/row_1_automation`` (class S, see its provenance.json), the case
  ``test_hamcp371_admission_core`` already serves from a 9.2.0 peer.
* Dashboard list and get: the DB-area envelopes
  (tests/fixtures/ha_mcp_9_1_0/dashboard/envelopes.json), which describe
  9.2.0 by source identity (``test_hamcp319_dashboard`` NINE_TWO note).

Nothing here contacts Home Assistant or a deployed endpoint; all secrets,
credentials and canaries are synthetic.
"""

from __future__ import annotations

import json
import sys
import unittest
from contextlib import contextmanager
from copy import deepcopy
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "hass_mcp_engineering_beta"), str(ROOT), str(ROOT / "tests")]

from mcp.server.fastmcp import FastMCP  # noqa: E402

from ha_mcp_engineering.providers.upstream_dashboard import (  # noqa: E402
    UpstreamDashboardProvider,
)
from ha_mcp_engineering.providers.upstream_read_gateway import (  # noqa: E402
    UpstreamReadGateway,
)
from ha_mcp_engineering.request_context import begin_request, end_request  # noqa: E402
from support.ha_mcp_redirect_peer import ALL_CANARIES, RedirectPeer  # noqa: E402
import test_hamcp319_dashboard as dashboard_fixtures  # noqa: E402
import test_hamcp319_no_redirect as part1  # noqa: E402
import test_hamcp319_no_redirect_matrix as part2  # noqa: E402
from support.retired_2_21 import lift_last_retirements_for_module


def setUpModule():
    # These tests cover the gateway class, which stays until HAMCP-652 deletes it.
    lift_last_retirements_for_module()

# HAMCP-730: the delegated config reads are retired (D10); the useful delegated
# read is the kept ha_get_system_health, with the synthetic HAMCP-129 reply.
HEALTH_RESULT = json.loads(
    (ROOT / "tests/fixtures/hamcp129/results-8.6.0.json").read_text(encoding="utf-8")
)["health_baseline"]["result"]
URL_PATH = dashboard_fixtures.URL_PATH
# Request types the peer sees for one successful client session (no redirect).
SESSION_REQUESTS = frozenset(
    {
        "initialize",
        "notifications/initialized",
        "get_stream",
        "tools/list:first",
        "tools/list:cursor",
        "tools/call",
        "delete",
    }
)


def reviewed_catalog(version: str) -> tuple[dict, ...]:
    return tuple(dashboard_fixtures.catalog(version))


@contextmanager
def observed_bindings():
    """Record every NoRedirectBinding the production clients create."""

    bindings: list = []
    token = part2._CELL_BINDINGS.set(bindings)
    try:
        with part2.recording_bindings():
            yield bindings
    finally:
        part2._CELL_BINDINGS.reset(token)


class _UsefulAssertions:
    def assert_no_redirect_cost(self, peer, bindings, result, *, label):
        counters = peer.counters
        self.assertTrue(bindings, f"{label}: no NoRedirectBinding was in the path")
        for binding in bindings:
            self.assertIsNone(binding.latch_code, label)
            self.assertEqual(binding.refuse_callers, [], label)
            self.assertEqual(binding.hook_redirects, 0, label)
            self.assertGreater(binding.hook_calls, 0, label)
        self.assertEqual(counters.destination_total(), 0, label)
        self.assertEqual(counters.injected, 0, label)
        self.assertLessEqual(set(counters.origin), SESSION_REQUESTS, label)
        self.assertGreater(counters.origin["tools/call"], 0, label)
        self.assertEqual(counters.origin["tools/call"], len(peer.calls), label)
        # Sessions open and close in pairs: one DELETE per initialize.
        self.assertEqual(counters.origin["delete"], counters.origin["initialize"], label)
        text = json.dumps(result, default=repr, sort_keys=True)
        for canary in ALL_CANARIES:
            self.assertNotIn(canary, text, label)


class NoRedirectUseful(_UsefulAssertions, unittest.IsolatedAsyncioTestCase):
    """Section 8.1 item 1: useful authorized success on every accepted form."""

    # -- delegated read (S-a, governed public read gateway) ------------------

    def _delegated_read_case(self, version: str):
        # One case for every 9.x release; version is kept for callers.
        return SimpleNamespace(
            public_tool="ha_get_system_health",
            public_arguments={},
            upstream=("ha_get_system_health", {}),
            structured=HEALTH_RESULT,
        )

    async def delegated_read(self, version: str, form: str):
        case = self._delegated_read_case(version)
        label = f"delegated_read {version} {form}"

        def handler(name, arguments):
            self.assertEqual((name, arguments), case.upstream, label)
            return deepcopy(case.structured)

        peer = RedirectPeer(
            version=version,
            form=form,
            tools=reviewed_catalog(version),
            page_size=30,
            call_handler=handler,
        )
        with observed_bindings() as bindings, peer.serve():
            gateway = UpstreamReadGateway()
            gateway.configure(
                replace(part1._settings(peer.url), ha_mcp_release_registry_enabled=False)
            )
            await gateway.initialize(FastMCP("synthetic-hamcp319-useful"))
            health = gateway.health_snapshot()
            self.assertEqual(health["admission_status"], "admitted_exact", label)
            self.assertEqual(health["compatibility_status"], "exact", label)
            self.assertIsNone(health["last_discovery_failure_category"], label)
            tool = gateway._registered_tool_registry.snapshot()[case.public_tool]
            _telemetry, token = begin_request("synthetic-hamcp319-useful-read")
            try:
                result = json.loads(await tool.run(case.public_arguments))
            finally:
                end_request(token)
        self.assertIs(result["success"], True, result)
        self.assertEqual(result["operation"], case.public_tool, result)
        metadata = result["metadata"]
        self.assertEqual(metadata["completeness"], "complete", result)
        self.assertEqual(metadata["upstream_tool"], case.upstream[0], result)
        self.assertEqual(metadata["upstream_version"], version, result)
        self.assertEqual(metadata["fallback"], "none", result)
        self.assertIs(metadata["fallback_occurred"], False, result)
        self.assertEqual(result["timing"]["upstream_request_count"], 1, result)
        self.assertEqual(peer.calls, [case.upstream], label)
        self.assertIs(result["data"]["baseline_available"], True, result)
        self.assertEqual(
            result["data"]["platform"]["hassio"]["host_os"],
            case.structured["health_info"]["data"]["hassio"]["info"]["host_os"],
            result,
        )
        self.assert_no_redirect_cost(peer, bindings, result, label=label)

    # -- governed dashboard list and get (S-c) -------------------------------

    async def dashboard_list_and_get(self, version: str, form: str):
        label = f"dashboard {version} {form}"
        configuration = {"title": "Before", "views": [{"title": "Home", "cards": []}]}
        rows = [dashboard_fixtures.listed()]
        config_hash = dashboard_fixtures.compute_config_hash_91(configuration)

        def handler(name, arguments):
            self.assertEqual(name, dashboard_fixtures.GETTER, label)
            self.assertIn(version, dashboard_fixtures.NINE_ONE, label)
            if arguments.get("list_only") is True:
                return dashboard_fixtures.fill(
                    dashboard_fixtures.ENVELOPES["list"], rows=deepcopy(rows), count=len(rows)
                )
            return dashboard_fixtures.fill(
                dashboard_fixtures.ENVELOPES["get_stored_config"],
                config=deepcopy(configuration),
                config_hash=config_hash,
                config_size_bytes=len(json.dumps(configuration)),
            ) | {"url_path": arguments["url_path"]}

        peer = RedirectPeer(
            version=version,
            form=form,
            tools=reviewed_catalog(version),
            page_size=30,
            call_handler=handler,
        )
        with observed_bindings() as bindings, peer.serve():
            provider = UpstreamDashboardProvider()
            provider.configure(part1._settings(peer.url))
            _telemetry, token = begin_request("synthetic-hamcp319-useful-dashboard")
            try:
                listing = await provider.list_dashboards(limit=200, response_limit=60_000)
                got = await provider.get_dashboard_config(
                    url_path=URL_PATH, force_reload=True, response_limit=60_000
                )
            finally:
                end_request(token)
            health = provider.health_snapshot()
        self.assertEqual(listing.completeness, "complete", label)
        self.assertEqual([row["url_path"] for row in listing.data["dashboards"]], [URL_PATH])
        self.assertEqual(got.completeness, "complete", label)
        self.assertEqual(got.data["configuration"], configuration, label)
        self.assertEqual(got.data["config_hash"], config_hash, label)
        self.assertIsNone(health["operator_remediation"], label)
        self.assertEqual(
            peer.calls,
            [
                (dashboard_fixtures.GETTER, {"list_only": True, "include_screenshot": False}),
                (
                    dashboard_fixtures.GETTER,
                    {
                        "url_path": URL_PATH,
                        "list_only": False,
                        "force_reload": True,
                        "include_screenshot": False,
                    },
                ),
            ],
            label,
        )
        self.assert_no_redirect_cost(
            peer, bindings, {"list": listing.data, "get": got.data}, label=label
        )

    async def _useful(self, version: str, form: str):
        for name, case in (
            ("delegated_read", self.delegated_read),
            ("dashboard_list_and_get", self.dashboard_list_and_get),
        ):
            with self.subTest(version=version, form=form, client=name):
                await case(version, form)

    async def test_920_no_redirect_useful_strict_full(self):
        await self._useful("9.2.0", "strict_full")


if __name__ == "__main__":
    unittest.main()
