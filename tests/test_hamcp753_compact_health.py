"""HAMCP-753: get_server_health gains an opt-in compact answer.

The full answer is about 47 KB on the offline test application alone
(governance is about half), so a client that only wants to know whether the
server is healthy pays for every per-family section. Ruling (architect, D4):
``detail`` takes ``"full"`` (the default) or ``"compact"``; the full answer
stays byte-identical to today's.

Compact is a projection of full: every value it carries is the full answer's
value at the same path, plus ``full_detail_available``. It keeps the server
identity and uptime, the Home Assistant connection, Core authority with its
recovery, and governance; it leaves out the per-family and diagnostic
sections. ``check_ha`` and ``deep_storage_audit`` work as in full.

Offline: the application is built from test settings with no Home Assistant
(``check_ha=False``), and the shared health snapshot is captured once and
replayed so both answers are compared on the same data.
"""

from __future__ import annotations

import asyncio
import copy
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import AsyncMock, patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "hass_mcp_engineering_beta"))
sys.path.insert(0, str(ROOT / "tests"))

from ha_mcp_engineering import secret_set  # noqa: E402
from ha_mcp_engineering.application import create_application  # noqa: E402
from ha_mcp_engineering.errors import ErrorCode  # noqa: E402
from ha_mcp_engineering.tools import compatibility, get_registered_server  # noqa: E402
from ha_mcp_engineering.trace_snapshots.runtime import TRACE_SNAPSHOTS  # noqa: E402

from test_beta_observability import settings  # noqa: E402

COMPACT_LIMIT_BYTES = 8 * 1024
# Every bounded source at its largest (Builder C, D4): about 10.5 KB.
WORST_CASE_LIMIT_BYTES = 16 * 1024
# Today's top-level sections in order (release/2.18.0 0e41d81e, this
# application): full keeps every one.
TODAY_SECTIONS = [
    "server", "runtime", "uptime_seconds", "home_assistant", "ordinary_fan",
    "ordinary_power", "ordinary_helper_value", "ordinary_device_configuration",
    "latency", "transport", "mcp_operation_count", "mcp_operation_methods",
    "registered_tool_count", "engineering_registered_tool_count",
    "dynamic_upstream_tool_count", "audit", "approval_identity", "logging",
    "sanitization", "recent_error_counts", "domain_outcome_counts",
    "provider_routing", "upstream_dashboard", "upstream_read_gateway",
    "delegated_tools", "home_assistant_core_authority", "dependency_analysis",
    "automation_reliability_analysis", "change_impact_analysis",
    "configuration_integrity_analysis", "incident_correlation",
    "handoff_generation", "rate_limiter", "redaction", "configuration",
    "tool_call_count", "retry_count", "timeout_count", "governance",
    "trace_watches",
]
COMPACT_KEEPS = ("server", "uptime_seconds", "home_assistant", "governance")
# Ruling (addendum point 3): compact keeps Core authority state and recovery,
# and F3 readiness with its faults (what HA Admin reads), each equal to full.
COMPACT_KEEPS_PATHS = (
    ("home_assistant_core_authority", "disposition"),
    ("home_assistant_core_authority", "configured"),
    ("home_assistant_core_authority", "initialized"),
    ("home_assistant_core_authority", "identity_agreement"),
    ("home_assistant_core_authority", "observed_core_version"),
    ("home_assistant_core_authority", "recovery"),
    ("governance", "f3", "readiness"),
    ("governance", "f3", "execution_ready"),
)
COMPACT_OMITS = (
    "latency", "logging", "sanitization", "upstream_dashboard",
    "upstream_read_gateway", "ordinary_fan", "ordinary_power",
    "ordinary_helper_value", "ordinary_device_configuration",
    "dependency_analysis", "automation_reliability_analysis",
    "change_impact_analysis", "configuration_integrity_analysis",
    "incident_correlation", "handoff_generation",
)


def run(coro):
    return asyncio.run(coro)


def leaves(value, path=()):
    if isinstance(value, dict) and value:
        for key, item in value.items():
            yield from leaves(item, (*path, key))
    else:
        yield path, value


def at(value, path):
    for key in path:
        if not isinstance(value, dict) or key not in value:
            raise KeyError(path)
        value = value[key]
    return value


class CompactHealthTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        create_application(settings(str(Path(self.tmp.name) / "audit.jsonl")))
        self.snapshot_calls: list[dict] = []
        real = compatibility.HEALTH.async_snapshot
        captured = run(real({"checked": False, "status": "not_checked"}))
        self.assertEqual(list(captured)[: len(TODAY_SECTIONS) - 1], TODAY_SECTIONS[:-1])

        async def replay(connection, **kwargs):
            self.snapshot_calls.append({"connection": connection, **kwargs})
            replayed = copy.deepcopy(captured)
            replayed["home_assistant"] = connection
            return replayed

        patcher = patch.object(compatibility.HEALTH, "async_snapshot", replay)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.watches = TRACE_SNAPSHOTS.watch_health()

    def answer(self, **arguments):
        raw = run(compatibility.get_server_health(check_ha=False, **arguments))
        payload = json.loads(raw)
        return raw, payload

    def data(self, **arguments):
        _raw, payload = self.answer(**arguments)
        self.assertTrue(payload["success"], payload)
        return payload["data"]

    def today(self) -> dict:
        # Exactly what today's action builds from the shared snapshot.
        expected = copy.deepcopy(self.snapshot_calls[-1])
        snapshot = run(compatibility.HEALTH.async_snapshot(expected.pop("connection")))
        snapshot["trace_watches"] = self.watches
        snapshot["server"]["build_sha"] = compatibility.BUILD_SHA
        snapshot["server"]["build_dirty"] = compatibility.BUILD_DIRTY
        return snapshot

    def test_the_default_answer_is_todays_full_answer(self):
        data = self.data()
        self.assertEqual(json.dumps(data), json.dumps(self.today()))
        self.assertEqual(list(data), TODAY_SECTIONS)
        self.assertNotIn("full_detail_available", data)

    def test_full_is_the_default_byte_for_byte(self):
        default = self.data()
        full = self.data(detail="full")
        self.assertEqual(json.dumps(full), json.dumps(default))
        self.assertEqual(json.dumps(full), json.dumps(self.today()))

    def test_compact_is_small(self):
        full_raw, _ = self.answer(detail="full")
        compact_raw, payload = self.answer(detail="compact")
        self.assertTrue(payload["success"], payload)
        self.assertLessEqual(len(compact_raw.encode()), COMPACT_LIMIT_BYTES)
        self.assertLess(len(compact_raw.encode()), len(full_raw.encode()))

    def test_every_compact_value_is_the_full_value_at_the_same_path(self):
        full = self.data(detail="full")
        compact = self.data(detail="compact")
        self.assertIs(compact.pop("full_detail_available"), True)
        checked = 0
        for path, value in leaves(compact):
            with self.subTest(path=path):
                self.assertEqual(at(full, path), value)
                checked += 1
        self.assertGreater(checked, 0)

    def test_compact_keeps_the_health_essentials(self):
        full = self.data(detail="full")
        compact = self.data(detail="compact")
        for section in COMPACT_KEEPS:
            with self.subTest(section=section):
                self.assertIn(section, compact)
        self.assertEqual(compact["server"], full["server"])
        self.assertEqual(compact["home_assistant"], full["home_assistant"])
        for path in COMPACT_KEEPS_PATHS:
            with self.subTest(path=path):
                self.assertEqual(at(compact, path), at(full, path))
        self.assertEqual(
            set(at(compact, ("governance", "f3", "readiness"))),
            {"request_ready", "execution_ready", "status", "faults",
             # HAMCP-919: the step lists that count towards the limit.
             "stored_step_lists"},
        )

    def test_compact_leaves_out_the_detail_sections(self):
        compact = self.data(detail="compact")
        for section in COMPACT_OMITS:
            with self.subTest(section=section):
                self.assertNotIn(section, compact)

    def test_check_ha_and_deep_storage_audit_work_in_compact(self):
        compact = self.data(detail="compact", deep_storage_audit=True)
        self.assertEqual(
            compact["home_assistant"],
            {
                "checked": False,
                "status": "not_checked",
                "rest_status": "not_checked",
                "websocket_status": "not_checked",
            },
        )
        self.assertIs(self.snapshot_calls[-1]["deep_storage_audit"], True)
        self.data(detail="compact")
        self.assertIs(self.snapshot_calls[-1]["deep_storage_audit"], False)

    def test_an_unknown_detail_is_refused(self):
        for detail in ("summary", "COMPACT", "", None, 1):
            with self.subTest(detail=detail):
                calls = len(self.snapshot_calls)
                _raw, payload = self.answer(detail=detail)
                self.assertFalse(payload["success"], payload)
                self.assertEqual(payload["error_code"], "invalid_request")
                self.assertEqual(len(self.snapshot_calls), calls)

    def test_an_unknown_detail_is_refused_before_the_home_assistant_probe(self):
        # Added in the r1 correction (Cursor 759-R1-F1): with the default
        # check_ha=True, a refused detail reads nothing from Home Assistant.
        for detail in ("summary", None):
            with self.subTest(detail=detail):
                calls = len(self.snapshot_calls)
                with patch.object(compatibility, "rest", new=AsyncMock()) as rest, \
                        patch.object(compatibility, "ws_command", new=AsyncMock()) as ws:
                    payload = json.loads(run(compatibility.get_server_health(detail=detail)))
                self.assertFalse(payload["success"], payload)
                self.assertEqual(payload["error_code"], "invalid_request")
                rest.assert_not_called()
                ws.assert_not_called()
                self.assertEqual(len(self.snapshot_calls), calls)
        # The same patches see the probe when detail is valid.
        with patch.object(compatibility, "rest", new=AsyncMock(return_value={})) as rest, \
                patch.object(compatibility, "ws_command", new=AsyncMock(return_value={})) as ws:
            payload = json.loads(run(compatibility.get_server_health(detail="compact")))
        self.assertTrue(payload["success"], payload)
        rest.assert_called_once()
        ws.assert_called_once()

    def test_the_schema_offers_exactly_the_reviewed_values(self):
        (tool,) = [
            tool for tool in run(get_registered_server().list_tools())
            if tool.name == "get_server_health"
        ]
        properties = tool.inputSchema["properties"]
        self.assertEqual(
            set(properties), {"check_ha", "deep_storage_audit", "detail"}
        )
        detail = properties["detail"]
        self.assertEqual(detail.get("default"), "full")
        self.assertEqual(sorted(detail.get("enum", [])), ["compact", "full", "operational_administration"])  # + HAMCP-893
        self.assertNotIn("detail", tool.inputSchema.get("required", []))

    def test_compact_stays_small_on_a_large_house(self):
        # Added with the implementation (Builder C, D4, LOAD RULE). Compact's
        # variable parts are bounded at their source: error counts are keyed
        # by error code, outcome counts by a fixed set, F3 faults by fault
        # category, and the warnings are fixed strings. Every one is filled
        # here with large counts, and every free value with a long string.
        # The 8 KB limit is for the fixture; this worst case has its own.
        worst = self.data(detail="full")
        big = 10**15
        worst["recent_error_counts"] = {code.value: big for code in ErrorCode}
        worst["domain_outcome_counts"] = {
            key: big for key in (
                "entity_not_found", "automation_not_found", "dashboard_not_found",
                "change_plan_not_found", "execution_task_not_found",
                "resource_not_found", "addon_not_found", "unsupported_operation",
            )
        }
        authority = worst["home_assistant_core_authority"]
        for key, value in list(authority.items()):
            if key != "recovery" and not isinstance(value, (bool, dict)):
                authority[key] = big if key.endswith("_count") else "v" * 64
        authority["recovery"] = {key: "r" * 64 for key in authority["recovery"]}
        governance = worst["governance"]
        for key, value in list(governance.items()):
            if isinstance(value, int) and not isinstance(value, bool):
                governance[key] = big
        governance["manual_review_warning"] = (
            "one_or_more_execution_tasks_require_manual_review"
        )
        f3 = governance["f3"]
        for key in ("nonterminal_execution_count", "manual_review_count", "corrupt_record_count"):
            f3[key] = big
        f3["readiness"]["faults"] = sorted({
            "effect_record_upgrade", "execution_storage", "health",
            "reconciliation", "recovery_child", "recovery_pass", "storage_read",
            "task_projection", "supervisor_stopped",
        })
        worst["uptime_seconds"] = float(big)

        async def replay(connection, **kwargs):
            answer = copy.deepcopy(worst)
            answer["home_assistant"] = connection
            return answer

        with patch.object(compatibility.HEALTH, "async_snapshot", replay):
            compact_raw, payload = self.answer(detail="compact")
        self.assertTrue(payload["success"], payload)
        self.assertEqual(len(payload["data"]["recent_error_counts"]), len(ErrorCode))
        self.assertLessEqual(len(compact_raw.encode()), WORST_CASE_LIMIT_BYTES)


def tearDownModule():
    # create_application installs the process-wide secret-path redaction
    # and the known-secret set (HAMCP-726).
    secret_set.reset()


if __name__ == "__main__":
    unittest.main()
