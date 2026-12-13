"""Release 2.17.0 (Builder C, native reads II): every Core command a native read
tool sends is inside that tool's lease (HAMCP-689 class rule).

The per-call authorizer commits and revalidates the leases a tool names in
``STATIC_TOOL_CORE_REQUIREMENTS`` and never checks which command a session
dispatches (``ha_core_readmission/routes.py``, HAMCP-673 note). This module
closes that gap in tests: it records every read set a service opens and every
command its session sends, and fails when a sent command is not a declared
read, or when the requirement of a declared read is not in the tool's lease, or
when a lease names a capability that is not a runtime capability profile.

The guard re-runs the existing suites of the tools Builder C changes
(list_helpers, get_scene_config, list_config_entries, get_overview); each later
row adds its own success, refusal and opt-in paths to those suites, so the
guard covers them as they land. Synthetic values only; nothing is contacted.
"""

from __future__ import annotations

from pathlib import Path
import re
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "hass_mcp_engineering_beta"), str(ROOT)]

import tests.test_hamcp591_native_helper_list as helper_suite  # noqa: E402
import tests.test_hamcp591_native_overview as overview_suite  # noqa: E402
import tests.test_hamcp684_overview as overview_fields_suite  # noqa: E402
import tests.test_hamcp645_native_reads as reads_suite  # noqa: E402
from ha_mcp_engineering.ha_core_readmission.profiles import CORE_RUNTIME_CAPABILITY_PROFILES  # noqa: E402
from ha_mcp_engineering.ha_core_readmission.routes import (  # noqa: E402
    STATIC_TOOL_CORE_REQUIREMENTS, static_tool_requirements,
)
from ha_mcp_engineering.native_reads import contracts  # noqa: E402
from ha_mcp_engineering.search import core_contracts as core  # noqa: E402

PROFILE_CAPABILITIES = frozenset(profile.capability_id for profile in CORE_RUNTIME_CAPABILITY_PROFILES)


def _route(template: str) -> re.Pattern:
    path = template.split("?", 1)[0]
    pattern = "".join(
        "[^/?]+" if part.startswith("{") else re.escape(part)
        for part in re.split(r"(\{[^}]+\})", path)
    )
    return re.compile(pattern + r"(?:\?.*)?\Z")


def sent_commands(calls) -> list[tuple[str, str, str]]:
    """``(transport, method, command or path)`` for every recorded send."""

    sent = []
    for call in calls:
        if call[0] == "rest":
            sent.append(("rest", call[1], call[2]))
        elif call[0] == "command":
            sent.append(("websocket", "", call[1]["type"]))
        elif call[0] == "batch":
            sent.extend(("websocket", "", payload["type"]) for payload in call[1])
        else:
            sent.append(("unknown", "", repr(call)))
    return sent


def _matches(read: core.CoreRead, send: tuple[str, str, str]) -> bool:
    transport, method, command = send
    if read.transport != transport:
        return False
    if transport == "websocket":
        return read.command == command
    verb, template = read.command.split(" ", 1)
    return verb == method and _route(template).match(command) is not None


def violations(tool: str, opened, calls, *, lease=None) -> list[str]:
    """Every way the recorded sends leave the tool's lease; empty when inside."""

    lease = set(static_tool_requirements(tool, {}) if lease is None else lease)
    found = [f"{tool}: lease names {name}, not a runtime capability profile"
             for name in sorted(lease - PROFILE_CAPABILITIES)]
    declared: set[str] = set()
    for reads in opened:
        unknown = sorted(set(reads) - set(core.READS))
        if unknown:
            found.append(f"{tool}: opened undeclared reads {unknown}")
            continue
        declared |= set(reads)
        for requirement in core.requirements_for(reads):
            if requirement not in lease:
                found.append(f"{tool}: opened reads needing {requirement}, outside its lease")
    for send in sent_commands(calls):
        matching = [read for read in core.READS.values() if read.name in declared and _matches(read, send)]
        if not matching:
            found.append(f"{tool}: sent {send} matching no read its session declared")
        elif not any(read.requirement in lease for read in matching):
            found.append(f"{tool}: sent {send} under a requirement outside its lease")
    return found


class LeaseGuard:
    """Mixin for a native-read suite: its every test must stay inside the lease."""

    TOOL = ""

    def setUp(self):
        super().setUp()
        self.opened: list[tuple] = []
        self.addCleanup(self._assert_inside_lease)

    def factory(self, reads):
        self.opened.append(tuple(reads))
        return super().factory(reads)

    def _assert_inside_lease(self):
        self.assertEqual(violations(self.TOOL, self.opened, self.calls), [])


class GuardSelfTests(unittest.TestCase):
    """The guard itself fails on each way out of a lease."""

    def test_a_send_inside_the_lease_passes(self):
        self.assertEqual(violations("get_scene_config", [("scene_config",)],
                                    [("rest", "GET", "/config/scene/config/1700000000001")]), [])

    def test_a_command_no_opened_read_declares_fails(self):
        self.assertEqual(
            violations("get_scene_config", [("scene_config",)], [("command", {"type": "person/list"})]),
            ["get_scene_config: sent ('websocket', '', 'person/list') matching no read its session declared"])

    def test_a_rest_path_outside_the_declared_route_fails(self):
        for method, path in (("GET", "/config/automation/config/1"), ("POST", "/config/scene/config/1"),
                             ("GET", "/config/scene/config/1/extra")):
            with self.subTest(method=method, path=path):
                self.assertEqual(len(violations("get_scene_config", [("scene_config",)],
                                                [("rest", method, path)])), 1)

    def test_a_batched_command_is_checked_per_payload(self):
        self.assertEqual(len(violations("get_scene_config", [("scene_config",)],
                                        [("batch", [{"type": "search/related"}])])), 1)

    def test_opened_reads_needing_an_unleased_requirement_fail(self):
        found = violations("get_scene_config", [("scene_config", "dashboard_config")], [])
        self.assertEqual(found, ["get_scene_config: opened reads needing core.dashboard_configuration_read,"
                                 " outside its lease"])

    def test_a_declared_read_sent_under_an_unleased_requirement_fails(self):
        found = violations("get_scene_config", [("persons",)], [("command", {"type": "person/list"})],
                           lease=("core.basic_rest_read",))
        self.assertIn("get_scene_config: sent ('websocket', '', 'person/list') under a requirement outside"
                      " its lease", found)

    def test_an_undeclared_read_name_fails(self):
        self.assertEqual(violations("get_scene_config", [("synthetic_unknown_read",)], []),
                         ["get_scene_config: opened undeclared reads ['synthetic_unknown_read']"])

    def test_a_lease_outside_the_runtime_profiles_fails(self):
        self.assertEqual(violations("get_scene_config", [], [], lease=("core.synthetic_unattested_read",)),
                         ["get_scene_config: lease names core.synthetic_unattested_read, not a runtime"
                          " capability profile"])


class StaticLeaseTests(unittest.TestCase):
    """Every native contract's reads need only what its lease row names."""

    def test_every_native_contract_reads_inside_its_lease(self):
        for name, contract in contracts.CONTRACTS.items():
            with self.subTest(name):
                self.assertIn(name, STATIC_TOOL_CORE_REQUIREMENTS)
                self.assertEqual(violations(name, [contract.reads], []), [])

    def test_every_helper_type_reads_inside_the_list_helpers_lease(self):
        for helper_type in contracts.HELPER_TYPES:
            with self.subTest(helper_type):
                self.assertEqual(violations("list_helpers", [contracts.helper_reads(helper_type)], []), [])


# The existing suites, re-run under the guard. Modules are imported, not their
# classes, so the loader does not run the originals twice in this module.
class HelperProjection(LeaseGuard, helper_suite.ProjectionTests):
    TOOL = "list_helpers"


class HelperEntityStatus(LeaseGuard, helper_suite.EntityStatusTests):
    TOOL = "list_helpers"


class HelperSources(LeaseGuard, helper_suite.SourceTests):
    TOOL = "list_helpers"


class HelperSanitization(LeaseGuard, helper_suite.SanitizationTests):
    TOOL = "list_helpers"


class HelperPaging(LeaseGuard, helper_suite.PagingTests):
    TOOL = "list_helpers"


class HelperTool(LeaseGuard, helper_suite.ToolTests):
    TOOL = "list_helpers"


class SceneConfig(LeaseGuard, reads_suite.SceneConfig):
    TOOL = "get_scene_config"


class ConfigEntries(LeaseGuard, reads_suite.ConfigEntries):
    TOOL = "list_config_entries"


class OverviewReply(LeaseGuard, overview_suite.ReplyTests):
    TOOL = "get_overview"


class OverviewCaps(LeaseGuard, overview_suite.CapTests):
    TOOL = "get_overview"


class OverviewTool(LeaseGuard, overview_suite.ToolTests):
    TOOL = "get_overview"


# HAMCP-684: the area name, state, learn_more_url and the opt-in entity pages
# read nothing new; every send stays in the overview's lease.
class OverviewAreaNames(LeaseGuard, overview_fields_suite.AreaNameTests):
    TOOL = "get_overview"


class OverviewCoreState(LeaseGuard, overview_fields_suite.CoreStateTests):
    TOOL = "get_overview"


class OverviewLearnMore(LeaseGuard, overview_fields_suite.LearnMoreUrlTests):
    TOOL = "get_overview"


class OverviewPlaceholders(LeaseGuard, overview_fields_suite.PlaceholderTests):
    TOOL = "get_overview"


class OverviewEntityPages(LeaseGuard, overview_fields_suite.EntityPageTests):
    TOOL = "get_overview"


class OverviewRefusals(LeaseGuard, overview_fields_suite.RefusalTests):
    TOOL = "get_overview"


if __name__ == "__main__":
    unittest.main()
