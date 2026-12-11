"""HAMCP-319 section 7 ledger row 16 (``ha_get_history``), re-pinned to ha-mcp 9.2.0. Offline.

Section 6.1 statistics projection ``ha-mcp-9.1.0-history-statistics-v1`` and
section 1.2 rule 3 state rows, through the real upstream read gateway with a
fake transport (the history-slices parser row is retired, HAMCP-511). Every call is an
8.5-shaped public call. HAMCP-437: each scenario is driven against the 9.2.0
gateway, whose ``upstream_history_9_2`` runs the unedited 9.1 projection on
the 9.1 shapes (equal in every real-Core 9.2.0 receipt,
``docs/evidence/hamcp371/s6``) and adds three counts. The shipped 8.5 public
result each 9.2.0 result must reach is the committed 8.5.0 side of the same
scenario, which the 8.5 gateway passed through unchanged. The fixtures are


class S (``tests/fixtures/ha_mcp_9_2_0/history/provenance.json``, cited at
ha-mcp 9.2.0 ``51e3aac7``; the 8.5.0 sides keep their 8.5.0 citations). Synthetic
data and credentials only; no live Home Assistant, no network.
"""
from __future__ import annotations

from copy import deepcopy
from dataclasses import replace
import json
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "hass_mcp_engineering_beta"), str(ROOT / "tests")]

from mcp.server.fastmcp import FastMCP  # noqa: E402


from ha_mcp_engineering.providers import upstream_history_9_1 as history  # noqa: E402
from ha_mcp_engineering.providers import upstream_history_9_2 as history_9_2  # noqa: E402
from ha_mcp_engineering.providers import upstream_reads_9_1  # noqa: E402
from ha_mcp_engineering.providers.upstream_read_gateway import UpstreamReadGateway  # noqa: E402
from ha_mcp_engineering.request_context import begin_request, end_request  # noqa: E402
from test_ha_mcp_production_readmission import _GatewayTransport, _settings  # noqa: E402
from support.ha_mcp_captures import capture  # noqa: E402  (HAMCP-437)

FIXTURES = json.loads(
    (ROOT / "tests/fixtures/ha_mcp_9_2_0/history/responses.json").read_text("utf-8")
)
PROVENANCE = json.loads(
    (ROOT / "tests/fixtures/ha_mcp_9_2_0/history/provenance.json").read_text("utf-8")
)
SCENARIOS = FIXTURES["scenarios"]
TOOL = "ha_get_history"
PINS = {"summary": False, "include_schema": False, "core_options": None}
CANARY = "SYNTHETIC-CANARY-319-HIST"
HISTORY_SCENARIOS = (
    "history_minimal", "history_attributes", "history_fields_typo", "history_timezone_failed",
)
STATISTICS_SCENARIOS = (
    "statistics_default_types", "statistics_requested_units_unknown_and_empty",
    "statistics_unitless_timezone_failed",
)
DROPPED_91_KEYS = {"end", "unit_source", "unit_reason", "statistics_metadata", "last_reset"}
# HAMCP-437: the release the gateway cases drive, and its three count fields.
CURRENT = "9.2.0"
COUNTS = ("fields_withheld", "fields_dropped_by_policy", "upstream_warnings_replaced")
# A peer URL whose parts occur in no result (the default host ``upstream``
# would also redact ``upstream_warnings_replaced``).
PEER_URL = "http://synthetic-host-319:9583/synthetic-history-secret-319/mcp"


def ok(payload):
    return {
        "isError": False,
        "structuredContent": deepcopy(payload),
        "content": [{"type": "text", "text": json.dumps(payload)}],
    }


def error(payload):
    return {"isError": True, "content": [{"type": "text", "text": json.dumps(payload, indent=2)}]}


def scenario(name, version):
    entry = SCENARIOS[name]
    side = "ha_mcp_9_2_0" if version in ("9.1.0", CURRENT) else "ha_mcp_8_5_0"
    return deepcopy(entry["arguments"]), deepcopy(entry[side])


def shipped_85(name):
    """The shipped 8.5 public result of a scenario (the 8.5 gateway passed it through)."""

    return scenario(name, "8.5.0")[1]


def projected(result):
    """The gateway ``data`` without the three 9.2.0 count fields."""

    return {k: v for k, v in result["data"].items() if k not in COUNTS}


def keys_anywhere(value) -> set:
    if isinstance(value, dict):
        found = set(value)
        for item in value.values():
            found |= keys_anywhere(item)
        return found
    if isinstance(value, list):
        found = set()
        for item in value:
            found |= keys_anywhere(item)
        return found
    return set()


def body(result):
    """The ha-mcp ``data`` object inside the gateway success envelope."""

    return result["data"]["data"]


def meta(result):
    """The ha-mcp timezone ``metadata`` inside the gateway success envelope."""

    return result["data"]["metadata"]


class Transport(_GatewayTransport):
    def __init__(self, tools, version):
        super().__init__(tools, version=version)
        self.sent = []
        self.response = None
        self.responder = None

    async def execute_read(self, tool, arguments, **kwargs):
        exchange = await super().execute_read(tool, arguments, **kwargs)
        self.sent.append((tool, deepcopy(arguments)))
        response = self.responder(tool, arguments) if self.responder else self.response
        return replace(exchange, call_result=deepcopy(response))


class _Base(unittest.IsolatedAsyncioTestCase):
    async def gateway(self, version):
        transport = Transport(capture(version)["tools"], version)
        gateway = UpstreamReadGateway()
        gateway.configure(
            replace(_settings("synthetic-no-key"), ha_mcp_release_registry_enabled=False,
                    upstream_dashboard_mcp_url=PEER_URL),
            transport=transport,
        )
        await gateway.initialize(FastMCP(f"synthetic-hamcp319-hist-{version}"))
        return gateway, transport

    async def call(self, version, arguments, response=None):
        gateway, transport = await self.gateway(version)
        transport.response = response
        _, token = begin_request("synthetic-hamcp319-hist")
        try:
            result = json.loads(await gateway._registered_tool_registry.snapshot()[TOOL].run(arguments))
        finally:
            end_request(token)
        return result, transport

    async def run_scenario(self, name, version):
        arguments, payload = scenario(name, version)
        result, transport = await self.call(version, arguments, ok(payload))
        self.assertIs(result.get("success"), True, result)
        self.assertEqual(result["metadata"]["upstream_version"], version)
        self.assertEqual(transport.sent, [(TOOL, self.wire(version, arguments))])
        return result

    @staticmethod
    def wire(version, arguments):
        if version not in ("9.1.0", CURRENT):
            return arguments
        out = {**arguments, **PINS}
        if out.get("source") == "statistics" and "statistic_types" in out:
            out["statistic_types"] = history.parse_statistic_types(out["statistic_types"])
        return out

    def refused(self, result, transport, *, dispatched, category):
        self.assertIs(result.get("success"), False, result)
        self.assertEqual(result["metadata"]["upstream_dispatch_occurred"], dispatched, result)
        self.assertEqual(result["details"]["failure_category"], category, result)
        self.assertEqual(len([s for s in transport.sent if s[0] == TOOL]), 1 if dispatched else 0)
        self.assertNotIn(CANARY, json.dumps(result))


class Row16HistoryParityTests(_Base):
    """Rule 3 state rows: 9.2.0 (9.1-shaped) rows reach the shipped 8.5 public result."""

    def assert_counts(self, result, *, withheld=0, replaced=0):
        self.assertEqual(set(result["data"]), {"data", "metadata", *COUNTS})
        self.assertEqual(result["data"]["fields_withheld"], withheld)
        self.assertEqual(result["data"]["upstream_warnings_replaced"], replaced)


class Row16StatisticsParityTests(_Base):
    """Section 6.1 ``ha-mcp-9.1.0-history-statistics-v1``, run by the 9.2.0 history row."""

    def expected_from_85(self, name, data85):
        """The 8.5 result with the section 6.1 unit difference applied."""

        expected = deepcopy(data85)
        payload = scenario(name, CURRENT)[1]
        for entity, upstream in zip(expected["entities"], payload["data"]["entities"]):
            entity["unit_of_measurement"] = upstream["unit_of_measurement"]
        return expected


class Row16RefusalTests(_Base):
    """Pre-dispatch refusals (zero peer calls) and fail-closed shapes."""

    async def assert_invalid_response(self, name, mutate):
        arguments, payload = scenario(name, CURRENT)
        mutate(payload)
        result, transport = await self.call(CURRENT, arguments, ok(payload))
        self.refused(result, transport, dispatched=True, category="invalid_response")
        return result

    async def assert_withheld(self, name, mutate, absent):
        """9.2.0 (S9 item 7): an unreviewed key is withheld and counted, not a whole-read refusal."""

        arguments, payload = scenario(name, CURRENT)
        mutate(payload)
        result, transport = await self.call(CURRENT, arguments, ok(payload))
        self.assertIs(result.get("success"), True, result)
        self.assertGreaterEqual(result["data"]["fields_withheld"], 1, result)
        self.assertFalse(absent & keys_anywhere(result["data"]), result)
        self.assertNotIn(CANARY, json.dumps(result))
        self.assertEqual(len([s for s in transport.sent if s[0] == TOOL]), 1)
        return result

    def test_91_parity_row_16_projection_registered_and_dispatch_pins(self):
        self.assertIs(upstream_reads_9_1._projector_tables()[TOOL][0], history.project)
        self.assertEqual(history.PROJECTION_ID, "ha-mcp-9.1.0-history-statistics-v1")
        # The 9.2.0 row runs its own time check and key filter, then the 9.1 projection.
        self.assertIs(history_9_2.PROJECTIONS[TOOL][0], history_9_2.project)
        self.assertEqual(history_9_2.dispatch_arguments({"entity_ids": "sensor.a"}),
                         {"entity_ids": "sensor.a", **PINS})
        self.assertEqual(history.dispatch_arguments({"entity_ids": "sensor.a"}),
                         {"entity_ids": "sensor.a", **PINS})
        # A caller value never overrides a pin.
        self.assertEqual(history.dispatch_arguments({"entity_ids": "sensor.a", "summary": True})["summary"], False)
        with self.assertRaises(ValueError):
            history.dispatch_arguments({"entity_ids": "sensor.a", "source": "statistics", "period": "decade"})

    def test_91_parity_row_16_completeness_reads_only_fixed_markers(self):
        unit = ("sensor.synthetic_energy: statistics output unit is unknown (statistics_metadata_missing); "
                "do not infer it from current state attributes.")
        self.assertEqual(history.completeness({"data": {"success": True}}), (False, []))
        self.assertEqual(history.completeness({"data": {"warnings": [unit, unit]}}),
                         (True, [history.UNITS_UNKNOWN_WARNING]))
        for payload in ({"data": {"warnings": [CANARY]}}, {"data": {"warnings": "x"}}, {"data": []}, None,
                        {"data": {"warnings": [{"text": CANARY}]}}):
            with self.subTest(payload=payload):
                self.assertEqual(history.completeness(payload), (True, [history.UNVERIFIED_WARNING]))

    def test_92_parity_row_16_fixture_provenance_covers_every_fixture(self):
        named = set(PROVENANCE["fixtures"])
        expected = {f"scenarios/{name}/{side}" for name in SCENARIOS for side in ("ha_mcp_9_2_0", "ha_mcp_8_5_0")}
        expected.add("refusals_8_5_0/statistics_invalid_period")
        self.assertEqual(named, expected)
        self.assertEqual({entry["class"] for entry in PROVENANCE["fixtures"].values()}, {"S"})


# HAMCP-511: HistorySlicesRowTests is retired. get_history_slices no longer
# maps through this row: it reads Core's /api/history/period natively
# (``history_slices/native.py``), so the gateway's slice reader, the
# per-release slice parsers and their envelopes are gone. Row 16 above still
# covers the delegated ``ha_get_history`` tool; the native read is covered by
# ``test_hamcp131_history_slices`` and ``test_hamcp511_native_history_slices``.


if __name__ == "__main__":
    unittest.main()
