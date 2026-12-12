"""HAMCP-703: the dependency index's startup build reads dashboards as itself.

The startup prewarm runs with no parent request, so its build used to carry
the ``anonymous`` caller, and every ``CoreReadSession`` refused it: index
generation 1 had no dashboards and blamed "authority changed". A build with no
parent now carries the named system identity ``dependency_index``, and a
``CoreReadSession`` admits that identity for the two dashboard reads only.

These tests drive the production chain: ``dependency_build_authority`` with no
parent, the real ``DashboardDependencyReader``, the real
``CoreDashboardProvider`` and a real ``CoreReadSession`` over a synthetic Core
socket. They also cover the follow-up notes: the default dashboard with no
saved configuration is recorded, not failed; audit rows carry the failure
reason code; ``failed_item_count`` counts dashboards, not component gaps; and a
failed list says so instead of "authority changed". All values are synthetic;
there is no live Home Assistant and no network.
"""

from __future__ import annotations

import ast
from pathlib import Path
import re
import sys
import time
from types import SimpleNamespace
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "hass_mcp_engineering_beta"), str(ROOT)]

from ha_mcp_engineering.dashboard_analysis import contracts as ac  # noqa: E402
from ha_mcp_engineering.dashboard_analysis.dependency_reader import (  # noqa: E402
    CAPABILITIES,
    DashboardDependencyReader,
)
from ha_mcp_engineering.dependency import authority as build_authority  # noqa: E402
from ha_mcp_engineering.dependency import global_sources as g  # noqa: E402
from ha_mcp_engineering.errors import HomeAssistantUnavailableError  # noqa: E402
from ha_mcp_engineering.providers.core_dashboard import (  # noqa: E402
    SESSION_READS,
    CoreDashboardProvider,
)
from ha_mcp_engineering import routing as routing_module  # noqa: E402
from ha_mcp_engineering.routing import AuthenticatedMcpGateway  # noqa: E402
from ha_mcp_engineering.request_context import (  # noqa: E402
    begin_request,
    current_caller_id,
    current_telemetry,
    end_request,
)
from ha_mcp_engineering.search import core_contracts as cc  # noqa: E402
from ha_mcp_engineering.search import core_reads  # noqa: E402
from ha_mcp_engineering.search.core_reads import CoreReadSession  # noqa: E402

from tests.hamcp640_support import (  # noqa: E402
    NOW, SECRET, TOKEN, Socket, begin_core_request,
)

SYSTEM_CALLER = "dependency_index"
USER_CALLER = "synthetic_authenticated_caller"
BUILD_LEASE = ("core.dependency_helper_planning",)
DASHBOARD_COMMANDS = {cc.READS[name].command for name in SESSION_READS}
# The walker reads every card of this one, so a read of it has no coverage gap.
CLEAN_CONFIG = {"views": [{"cards": [{"type": "tile", "entity": "light.synthetic_lamp"}]}]}
GAP_CONFIG = {"title": "Synthetic gaps", "views": [{"title": "Gaps", "cards": [
    {"type": "custom:synthetic-card-one", "entity": "light.synthetic_lamp"},
    {"type": "custom:synthetic-card-two", "entity": "light.synthetic_lamp"},
]}]}


class Runtime:
    """One synthetic Core runtime: the build lease, the dashboard lease and the reads."""

    generation = 7

    def __init__(self):
        self.current_observation = SimpleNamespace(version="2026.11.3", fingerprint="f" * 64)
        self.acquired: list[tuple] = []
        self.ended: list[str] = []

    def route_status(self, requirements):
        return {"available": True, "disposition": "admitted", "reason_codes": [],
                "generation": self.generation}

    def acquire(self, capabilities):
        self.acquired.append(tuple(capabilities))
        return object()

    def consume(self, authority):
        return ("synthetic-commit",)

    def revalidate(self, authority, commits):
        return True

    def finish(self, commits):
        self.ended.append("finish")

    def release(self, authority):
        self.ended.append("release")

    def dependency_semantic_evidence(self, authority, commits):
        return SimpleNamespace(synthetic=True)


class RecordingSocket(Socket):
    """Records each Core command with the caller and tool it was sent under."""

    def __init__(self):
        super().__init__()
        self.dispatches: list[tuple[str, str, str | None]] = []

    def _note(self, payload):
        telemetry = current_telemetry()
        self.dispatches.append((payload.get("type"), current_caller_id(),
                                telemetry.tool_name if telemetry is not None else None))

    async def command(self, payload):
        self._note(payload)
        return await super().command(payload)

    async def command_batch(self, payloads):
        for payload in payloads:
            self._note(payload)
        return await super().command_batch(payloads)


class Audit:
    def __init__(self):
        self.events: list[dict] = []

    def write(self, event):
        self.events.append(event)

    def rows(self, event):
        return [row for row in self.events if row["event"] == event]


class Base(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.socket = RecordingSocket()
        self.socket.bodies = {path: CLEAN_CONFIG for path in ("synthetic-main", "synthetic-wall", None)}
        self.runtime = Runtime()
        self.provider = CoreDashboardProvider()
        self.provider.configure(
            SimpleNamespace(access_secret=SECRET, ha_token=TOKEN),
            lambda reads: CoreReadSession(None, self.socket, self.runtime, reads, clock=lambda: NOW),
        )
        self.audit = Audit()
        self.reader = DashboardDependencyReader(self.runtime, self.provider, audit=self.audit,
                                                known_secrets=(SECRET,))

    async def build(self):
        """The startup prewarm's shape: no parent request around the build."""
        self.assertIsNone(current_telemetry())
        with build_authority.dependency_build_authority(self.runtime, time.monotonic() + 60):
            return await g.collect_dashboard_sources(self.reader, secret=SECRET)

    async def user_build(self, caller=USER_CALLER):
        telemetry, token = begin_core_request()
        telemetry.caller_id = caller
        try:
            with build_authority.dependency_build_authority(self.runtime, time.monotonic() + 60):
                return await g.collect_dashboard_sources(self.reader, secret=SECRET)
        finally:
            end_request(token)


class StartupBuildIdentityTests(Base):
    async def test_startup_build_reads_every_dashboard_as_dependency_index(self):
        result = await self.build()
        self.assertEqual(result["outcomes"], {"lovelace": "read", "synthetic-main": "read",
                                              "synthetic-wall": "read"})
        self.assertEqual(result["coverage"].completeness, "complete")
        self.assertEqual(result["coverage"].failed_item_count, 0)
        self.assertTrue(self.socket.dispatches)
        self.assertEqual({caller for _, caller, _ in self.socket.dispatches}, {SYSTEM_CALLER})
        self.assertEqual(self.runtime.acquired, [BUILD_LEASE, CAPABILITIES])
        self.assertEqual(self.runtime.ended, ["finish", "finish"])
        for row in self.audit.events:
            self.assertEqual((row["result_status"], row["reason_code"]), ("success", None), row)

    async def test_startup_build_sends_only_the_dashboard_lease_commands(self):
        # Lease rule: a build may send only what its dashboard lease names.
        self.socket.bodies.pop(None)
        self.socket.bodies.pop("synthetic-wall")
        await self.build()
        sent = {command for command, _, _ in self.socket.dispatches}
        self.assertEqual(sent, DASHBOARD_COMMANDS)
        self.assertEqual(DASHBOARD_COMMANDS, {"lovelace/dashboards/list", "lovelace/config"})
        self.assertEqual(set(cc.requirements_for(SESSION_READS)), {cc.READS["dashboards"].requirement})
        self.assertEqual({tool for _, _, tool in self.socket.dispatches},
                         {"dependency_dashboard_list", "dependency_dashboard_read"})

    async def test_user_triggered_build_keeps_the_user_caller(self):
        result = await self.user_build()
        self.assertEqual(result["coverage"].completeness, "complete")
        self.assertEqual({caller for _, caller, _ in self.socket.dispatches}, {USER_CALLER})

    async def test_a_parent_request_never_gets_the_system_identity(self):
        # An anonymous parent stays anonymous: the identity is only for "no parent".
        result = await self.user_build(caller="anonymous")
        self.assertEqual(self.socket.dispatches, [])
        self.assertEqual(result["coverage"].completeness, "unavailable")
        self.assertEqual([row["reason_code"] for row in self.audit.rows("dependency_dashboard_list")],
                         ["authority_unavailable"])

    async def test_the_system_identity_does_not_outlive_the_build(self):
        await self.build()
        self.assertIsNone(current_telemetry())
        self.assertEqual(current_caller_id(), "anonymous")

    async def test_one_name_for_the_system_identity(self):
        self.assertEqual(build_authority.SYSTEM_CALLER, SYSTEM_CALLER)
        self.assertEqual(dict(core_reads.SYSTEM_CALLER_READS), {SYSTEM_CALLER: frozenset(SESSION_READS)})


class SystemIdentityAllowlistTests(Base):
    """Class test: the system identity opens the two dashboard reads and nothing else."""

    OTHER_READS = tuple(sorted(set(cc.READS) - set(SESSION_READS)))

    def open(self, reads):
        return CoreReadSession(None, self.socket, self.runtime, reads, clock=lambda: NOW)

    def refused(self, reads):
        with self.assertRaises(cc.CoreReadError) as caught:
            self.open(reads)
        self.assertEqual(caught.exception.details, {"reason": "authority_unavailable"})

    async def test_every_other_read_is_refused_inside_a_startup_build(self):
        self.assertTrue(self.OTHER_READS)
        with build_authority.dependency_build_authority(self.runtime, time.monotonic() + 60):
            self.assertEqual(current_caller_id(), SYSTEM_CALLER)
            for name in self.OTHER_READS:
                with self.subTest(read=name):
                    self.refused((name,))
                    self.refused(("dashboards", name))
                    self.refused(("dashboards", "dashboard_config", name))
            for reads in (("dashboards",), ("dashboard_config",), SESSION_READS):
                with self.subTest(reads=reads):
                    self.assertEqual(self.open(reads).reads, frozenset(reads))
        self.assertEqual(self.socket.dispatches, [])

    async def test_anonymous_is_still_refused_the_dashboard_reads(self):
        for reads in (("dashboards",), SESSION_READS):
            self.refused(reads)
        telemetry, token = begin_request()
        try:
            telemetry.core_dispatch_authorizer = lambda: True
            self.assertEqual(current_caller_id(), "anonymous")
            self.refused(SESSION_READS)
        finally:
            end_request(token)

    async def test_an_authenticated_caller_keeps_every_read(self):
        telemetry, token = begin_core_request()
        try:
            for name in self.OTHER_READS:
                with self.subTest(read=name):
                    self.assertEqual(self.open((name,)).reads, frozenset((name,)))
        finally:
            end_request(token)


class RoutedCallerIdTests(unittest.TestCase):
    """A routed request can never carry the system identity.

    The gateway sets a request's caller id to the first 12 hex digits of the
    SHA-256 of the client address. ``dependency_index`` is not 12 hex digits,
    so no client address yields it. The guarantee rests on that derivation:
    against ``anonymous`` the system identity would widen access.
    """

    HEX12 = re.compile(r"[0-9a-f]{12}")
    ADDRESSES = ("192.0.2.10", "198.51.100.7", "2001:db8::1", "::1", "127.0.0.1", "unknown", "",
                 SYSTEM_CALLER, "anonymous", "trace_watch", " dependency_index", "DEPENDENCY_INDEX")

    def test_a_derived_caller_id_is_never_the_system_identity(self):
        self.assertIsNone(self.HEX12.fullmatch(SYSTEM_CALLER))
        for address in self.ADDRESSES:
            with self.subTest(address=address):
                caller = AuthenticatedMcpGateway._caller_id(address)
                self.assertRegex(caller, r"\A[0-9a-f]{12}\Z")
                self.assertNotIn(caller, (SYSTEM_CALLER, "anonymous"))

    def test_the_gateway_sets_the_caller_id_only_from_the_derivation(self):
        tree = ast.parse(Path(routing_module.__file__).read_text(encoding="utf-8"))
        targets = [node for node in ast.walk(tree) if isinstance(node, ast.Assign)
                   for target in node.targets
                   if isinstance(target, ast.Attribute) and target.attr == "caller_id"]
        self.assertEqual(len(targets), 1)
        (assignment,) = targets
        self.assertIsInstance(assignment.value, ast.Name)
        sources = [node.value for node in ast.walk(tree) if isinstance(node, ast.Assign)
                   for target in node.targets
                   if isinstance(target, ast.Name) and target.id == assignment.value.id]
        self.assertEqual(len(sources), 1)
        (source,) = sources
        self.assertIsInstance(source, ast.Call)
        self.assertEqual(ast.unparse(source.func), "self._caller_id")


class NoSavedDefaultTests(Base):
    async def test_default_without_saved_configuration_is_recorded_not_failed(self):
        self.socket.bodies.pop(None)
        result = await self.build()
        coverage = result["coverage"]
        self.assertEqual(result["outcomes"], {"lovelace": "no_saved_configuration",
                                              "synthetic-main": "read", "synthetic-wall": "read"})
        self.assertEqual(coverage.completeness, "complete")
        self.assertEqual(coverage.failed_item_count, 0)
        self.assertEqual(result["errors"], [])
        self.assertEqual(coverage.warnings[0],
                         "Dashboards read: 2 of 3 listed; 1 with no saved configuration "
                         "(the auto-generated default)")
        self.assertIn("Dashboards no_saved_configuration: lovelace", coverage.warnings)
        self.assertEqual(result["profile"]["outcome_counts"],
                         {"read": 2, "no_saved_configuration": 1})
        reads = self.audit.rows("dependency_dashboard_read")
        self.assertEqual(sorted((row["result_status"], row["reason_code"] or "") for row in reads),
                         [("no_saved_configuration", "no_saved_configuration"),
                          ("success", ""), ("success", "")])
        self.assertNotIn("failed_or_cancelled", {row["result_status"] for row in self.audit.events})

    async def test_a_listed_dashboard_without_saved_configuration_still_fails(self):
        self.socket.bodies.pop("synthetic-wall")
        result = await self.build()
        coverage = result["coverage"]
        self.assertEqual(result["outcomes"]["synthetic-wall"], "failed")
        self.assertEqual(coverage.completeness, "partial")
        self.assertEqual(coverage.failed_item_count, 1)
        self.assertEqual(result["errors"], [("dashboard_read_source_rejected", 1)])
        failed = [row for row in self.audit.rows("dependency_dashboard_read")
                  if row["result_status"] != "success"]
        self.assertEqual([(row["result_status"], row["reason_code"]) for row in failed],
                         [("failed_or_cancelled", "no_saved_configuration")])

    async def test_the_collector_admits_no_saved_configuration_for_the_default_only(self):
        # The collector does not trust the reader to scope the reason: a listed
        # dashboard reported with no saved configuration is still a failure.
        result = await g.collect_dashboard_sources(_NoSavedReader(), secret=SECRET)
        coverage = result["coverage"]
        self.assertEqual(result["outcomes"], {"lovelace": "no_saved_configuration",
                                              "synthetic-wall": "failed"})
        self.assertEqual(coverage.completeness, "partial")
        self.assertEqual(coverage.failed_item_count, 1)
        self.assertEqual(result["errors"], [("dashboard_read_no_saved_configuration", 1)])

    async def test_the_public_integrity_error_is_unchanged(self):
        self.socket.bodies.pop(None)
        telemetry, token = begin_core_request()
        try:
            with self.assertRaises(ac.AnalysisError) as caught:
                await self.provider.get_analysis_configuration(
                    url_path="lovelace", authorize=lambda: None, budget=_Budget())
        finally:
            end_request(token)
        self.assertEqual(caught.exception.reason, "source_rejected")
        self.assertEqual(caught.exception.details, {"reason": "source_rejected"})
        self.assertNotIn("no_saved_configuration", ac.REASONS)


class FailureCountAndReasonTests(Base):
    async def test_failed_item_count_counts_dashboards_not_component_gaps(self):
        self.socket.bodies["synthetic-main"] = GAP_CONFIG
        self.socket.bodies.pop("synthetic-wall")
        result = await self.build()
        coverage = result["coverage"]
        gap_keys = {key for key, _ in result["errors"]} - {"dashboard_read_source_rejected"}
        self.assertTrue(gap_keys, result["errors"])
        self.assertGreater(sum(count for key, count in result["errors"] if key in gap_keys), 1)
        self.assertEqual(coverage.completeness, "partial")
        self.assertEqual(coverage.failed_item_count, 1)
        for key in gap_keys:
            self.assertTrue(any(line.startswith(f"{key}: ") for line in coverage.warnings), key)

    async def test_component_gaps_alone_are_partial_with_no_failed_item(self):
        self.socket.bodies["synthetic-main"] = GAP_CONFIG
        result = await self.build()
        self.assertEqual(result["coverage"].completeness, "partial")
        self.assertEqual(result["coverage"].failed_item_count, 0)
        self.assertTrue(result["errors"])

    async def test_failed_list_names_its_reason_not_an_authority_change(self):
        self.socket.list_error = HomeAssistantUnavailableError()
        result = await self.build()
        coverage = result["coverage"]
        self.assertEqual(coverage.completeness, "unavailable")
        self.assertEqual(coverage.failed_item_count, 1)
        self.assertIsNone(result["current"])
        self.assertIn("Dashboard list failed (connection_failed); no dashboard was read.",
                      coverage.warnings)
        self.assertEqual([(row["result_status"], row["reason_code"])
                          for row in self.audit.rows("dependency_dashboard_list")],
                         [("failed_or_cancelled", "connection_failed")])
        visible = _diagnostics(result).visible()
        self.assertEqual(visible.coverage[0], coverage)
        self.assertFalse(any("authority changed" in line for line in visible.coverage[0].warnings))

    async def test_a_real_authority_change_after_a_listed_build_is_still_withheld(self):
        result = await self.build()
        self.assertIsNotNone(result["current"])
        self.runtime.generation = 8
        visible = _diagnostics(result).visible()
        self.assertEqual(visible.coverage[0].completeness, "unavailable")
        self.assertIn("Dashboard provider authority changed; cached dashboard evidence is withheld.",
                      visible.coverage[0].warnings)

    async def test_no_reader_is_one_failed_item(self):
        result = await g.collect_dashboard_sources(None, secret=SECRET)
        self.assertEqual(result["coverage"].completeness, "unavailable")
        self.assertEqual(result["coverage"].failed_item_count, 1)

    async def test_each_unread_listed_dashboard_is_one_failed_item(self):
        self.socket.listing = [*self.socket.listing,
                               *({"id": f"synthetic_{n}", "url_path": f"synthetic-{n}", "mode": "storage",
                                  "title": f"Synthetic {n}", "require_admin": False,
                                  "show_in_sidebar": True, "icon": "mdi:view-dashboard"}
                                 for n in ("x1", "x2"))]
        result = await self.build()
        unread = [path for path, outcome in result["outcomes"].items()
                  if outcome not in ("read", "no_saved_configuration")]
        self.assertEqual(sorted(unread), ["synthetic-x1", "synthetic-x2"])
        self.assertEqual(result["coverage"].failed_item_count, 2)
        self.assertEqual([(row["result_status"], row["reason_code"])
                          for row in self.audit.rows("dependency_dashboard_read")
                          if row["result_status"] != "success"],
                         [("failed_or_cancelled", "no_saved_configuration")] * 2)


class _NoSavedReader:
    """A stub reader that reports every dashboard as having no saved configuration."""

    provenance = "synthetic stub reader"

    def current(self):
        return True

    def session(self):
        class _Session:
            async def __aenter__(self):
                return self

            async def __aexit__(self, *exc):
                return False

            async def list(self, limit):
                return {"dashboards": [{"url_path": "lovelace"}, {"url_path": "synthetic-wall"}]}

            async def read(self, path):
                return {"failure": "no_saved_configuration"}

        return _Session()


class _Budget:
    requests = 0

    def remaining(self):
        return 30.0

    def charge(self, size):
        return None


def _diagnostics(result):
    return g.GlobalSourceDiagnostics((), (result["coverage"],), "synthetic",
                                     authority_current=result["current"])


if __name__ == "__main__":
    unittest.main()
