"""HAMCP-411 truthfulness bundle (2.8.0 item I3).

- HAMCP-411 (HAAC-E041): an oversize get_history returns whole rows marked
  partial with counts and a continuation, never a cut result read complete.
- HAMCP-412 (HAAC-E027): a device-configuration refusal's public error_code
  names its category, within the existing codes.
- HAMCP-413 (HAAC-E046): a concurrent history or incident-log read is a
  retryable busy refusal, not an unavailable provider.
- HAMCP-408 (HAAC-E051): a reviewed delegated read that is not published says
  the upstream (or that tool) is not admitted; dispatch stays at zero.
- HAMCP-409: values kept from the last successful discovery are marked stale
  while discovery fails.
- HAMCP-414: provider_routing.standard_ha_mcp_delegation follows the current
  delegated-read admission.
- HAMCP-539: an oversize history redacts the configured secret path as a
  history that fits does, and is sized and continued on the redacted rows.
"""

from __future__ import annotations

import asyncio
from dataclasses import replace
import hashlib
import json
from pathlib import Path
import secrets
import sys
import unittest
from unittest.mock import patch

from mcp.server.fastmcp import FastMCP


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "hass_mcp_engineering_beta"))

from ha_mcp_engineering import secret_paths as _hamcp288_secret_paths  # noqa: E402
from ha_mcp_engineering.capabilities import (  # noqa: E402
    delegated_tools_admitted,
    replace_dynamic_upstream_capabilities,
    reviewed_delegated_read_names,
)
from ha_mcp_engineering.device_configuration.contracts import (  # noqa: E402
    REFUSAL_CODES,
    DeviceConfigurationRefusal,
)
from ha_mcp_engineering.errors import ErrorCode  # noqa: E402
from ha_mcp_engineering.health import HealthRegistry  # noqa: E402
from ha_mcp_engineering.history_slices.contracts import HistorySlicesError  # noqa: E402
from ha_mcp_engineering.identifiers import require_entity_id  # noqa: E402
from ha_mcp_engineering.incident_logs.contracts import IncidentLogsError  # noqa: E402
from ha_mcp_engineering.models.responses import dump_json  # noqa: E402
from ha_mcp_engineering.providers.dispatch import CanonicalProviderDispatcher  # noqa: E402
from ha_mcp_engineering.providers.upstream_read_gateway import (  # noqa: E402
    UpstreamReadGateway,
)
from ha_mcp_engineering.tool_framework import map_exception, run_structured  # noqa: E402
from ha_mcp_engineering.tools import compatibility  # noqa: E402

from tests.test_hamcp164_core_gate_fail_closed import (  # noqa: E402
    RecordingCore,
    call,
    failure_payload,
    gateway_for,
    tool_result,
)
from tests.test_hamcp288_secret_path_containment import WINDOW, url, views  # noqa: E402
from tests.test_readonly_upstream_gateway import (  # noqa: E402
    SequencedDiscoveryTransport,
    catalog_tool,
    policy,
    policy_entry,
    settings,
)


def history_rows(count: int, *, with_time: bool = True) -> list[dict]:
    rows = []
    for index in range(count):
        row = {"entity_id": "sensor.synthetic", "state": f"{index:06d}"}
        if with_time:
            row["last_changed"] = (
                f"2026-11-16T{index // 3600 % 24:02d}:{index // 60 % 60:02d}:"
                f"{index % 60:02d}+00:00"
            )
        rows.append(row)
    return rows


class BoundedHistoryTests(unittest.TestCase):
    """HAMCP-411 (HAAC-E041)."""

    def bounded(self, data):
        limited = replace(compatibility.SETTINGS, response_size_limit=60_000)
        with patch.object(compatibility, "SETTINGS", limited):
            return compatibility._bounded_history("sensor.synthetic", data)

    def test_history_inside_the_budget_is_returned_unchanged(self):
        data = [history_rows(5)]
        self.assertEqual(json.loads(self.bounded(data)), data)

    def test_oversize_history_returns_whole_rows_marked_partial(self):
        rows = history_rows(3000)
        envelope = json.loads(self.bounded([rows]))
        metadata = envelope["metadata"]
        returned = envelope["data"][0]
        self.assertEqual(metadata["completeness"], "partial")
        self.assertIs(metadata["truncated"], True)
        self.assertIs(metadata["has_more"], True)
        self.assertEqual(metadata["total_states"], 3000)
        self.assertEqual(metadata["returned_states"], len(returned))
        self.assertGreater(len(returned), 0)
        self.assertLess(len(returned), 3000)
        # Whole rows, in order, exactly as received: nothing cut inside a row.
        self.assertEqual(returned, rows[: len(returned)])
        following = rows[len(returned)]["last_changed"]
        self.assertEqual(metadata["cursor"], following)
        self.assertEqual(
            metadata["continuation"],
            {
                "tool": "get_history_slices",
                "arguments": {"entity_id": "sensor.synthetic", "start": following},
            },
        )
        self.assertIn("first %d of 3000" % len(returned), envelope["warnings"][0])
        self.assertLessEqual(
            len(json.dumps([returned], separators=(",", ":"))),
            60_000 - compatibility.HISTORY_ENVELOPE_RESERVE,
        )

    def test_oversize_history_without_a_time_has_no_cursor(self):
        envelope = json.loads(self.bounded([history_rows(3000, with_time=False)]))
        self.assertIsNone(envelope["metadata"]["cursor"])
        self.assertIsNone(envelope["metadata"]["continuation"])
        self.assertIn("Request fewer hours", envelope["warnings"][0])

    def test_other_shapes_keep_the_generic_bound(self):
        data = [history_rows(1500), history_rows(1500)]
        with patch.object(compatibility, "dump", return_value="generic") as dump:
            self.assertEqual(self.bounded(data), "generic")
        dump.assert_called_once_with(data)

    def test_dispatcher_never_reports_a_size_bounded_result_complete(self):
        rows = [history_rows(2000)]

        async def run():
            return json.loads(
                await CanonicalProviderDispatcher().execute(
                    "get_history",
                    lambda: dump_json(rows),
                    arguments={"entity_id": "sensor.synthetic", "hours": 24, "minimal": True},
                    response_limit=60_000,
                )
            )

        out = asyncio.run(run())
        self.assertEqual(out["metadata"]["source_coverage"][0]["completeness"], "partial")
        self.assertTrue(out["warnings"])

    def test_dispatcher_render_bound_is_reported_truncated(self):
        rows = [[{"entity_id": "sensor.synthetic", "state": "x" * 50}] * 200]

        async def run():
            return json.loads(
                await CanonicalProviderDispatcher().execute(
                    "get_history",
                    lambda: dump_json(rows),
                    arguments={"entity_id": "sensor.synthetic", "hours": 24, "minimal": True},
                    response_limit=12_000,
                )
            )

        out = asyncio.run(run())
        self.assertIs(out["response_completeness"]["truncated"], True)
        self.assertIn("/data", out["response_completeness"]["omitted_paths"])
        self.assertNotIn("data", out)

    def test_dispatcher_keeps_complete_when_nothing_was_bounded(self):
        rows = [history_rows(3)]

        async def run():
            return json.loads(
                await CanonicalProviderDispatcher().execute(
                    "get_history",
                    lambda: dump_json(rows),
                    arguments={"entity_id": "sensor.synthetic", "hours": 24, "minimal": True},
                    response_limit=60_000,
                )
            )

        out = asyncio.run(run())
        self.assertEqual(out["metadata"]["source_coverage"][0]["completeness"], "complete")
        self.assertEqual(out["data"], rows)
        self.assertNotIn("response_completeness", out)


# HAMCP-539: today's output (base 0d322932, before HAMCP-539) of
# _bounded_history("sensor.synthetic", [history_rows(5)]) with a response
# limit of HISTORY_ENVELOPE_RESERVE + 200 (the oversize branch), and the
# SHA-256 of its output for [history_rows(3000)] at 60 000.
BASE_SMALL_OVERSIZE = (
    '{"success": true, "operation": "get_history", "data": [[{"entity_id": "sensor.synthetic", '
    '"state": "000000", "last_changed": "2026-11-16T00:00:00+00:00"}, {"entity_id": '
    '"sensor.synthetic", "state": "000001", "last_changed": "2026-11-16T00:00:01+00:00"}]], '
    '"warnings": ["History exceeded the response size limit: returned the first 2 of 5 states '
    'as whole rows. Continue from metadata.cursor with get_history_slices."], "metadata": '
    '{"completeness": "partial", "truncated": true, "has_more": true, "returned_states": 2, '
    '"total_states": 5, "cursor": "2026-11-16T00:00:02+00:00", "continuation": {"tool": '
    '"get_history_slices", "arguments": {"entity_id": "sensor.synthetic", "start": '
    '"2026-11-16T00:00:02+00:00"}}}}'
)
BASE_FULL_OVERSIZE_SHA256 = "ebec85d39c2384c715b36e2df9fa73178ca4ed38ee2d0b8788b11f19d193295f"


def compact_size(value) -> int:
    return len(json.dumps(value, separators=(",", ":"), default=str))


class BoundedHistorySecretPathTests(unittest.TestCase):
    """HAMCP-539: both branches of the history bound redact the secret path alike.

    The rows are redacted before they are sized, so the prefix, its cursor and
    its continuation are those of the rows the reply carries, and the reply is
    rendered through the redacting serializer. Synthetic canaries only.
    """

    LIMIT = 60_000
    MARKER = _hamcp288_secret_paths.MARKER

    def setUp(self):
        self.use("private_SYNTH539" + secrets.token_urlsafe(12))
        self.addCleanup(_hamcp288_secret_paths.reset)

    def use(self, secret):
        self.secret = secret
        _hamcp288_secret_paths.configure(url(secret))

    def bounded(self, data, *, limit=LIMIT, entity_id="sensor.synthetic"):
        limited = replace(compatibility.SETTINGS, response_size_limit=limit)
        with patch.object(compatibility, "SETTINGS", limited):
            return compatibility._bounded_history(entity_id, data)

    def served(self, data, *, entity_id="sensor.synthetic"):
        limited = replace(compatibility.SETTINGS, response_size_limit=self.LIMIT)

        async def run():
            with patch.object(compatibility, "SETTINGS", limited):
                return await CanonicalProviderDispatcher().execute(
                    "get_history",
                    lambda: compatibility._bounded_history(entity_id, data),
                    arguments={"entity_id": entity_id, "hours": 24, "minimal": True},
                    response_limit=self.LIMIT,
                )

        return asyncio.run(run())

    def assert_no_leak(self, text):
        # No eight-character run of the canary in any decoded view; the
        # public ``private_`` prefix alone is not a run. Never prints it.
        runs = {self.secret[index:index + WINDOW]
                for index in range(len(self.secret) - WINDOW + 1)} - {"private_"}
        self.assertFalse(any(run in view for view in views(text) for run in runs),
                         "secret path canary leaked")

    def rows(self, count, *, copies=1):
        rows = history_rows(count)
        for row in rows:
            row["state"] += (" " + url(self.secret)) * copies
        return rows

    def redacted(self, rows):
        return [{key: value.replace(self.secret, self.MARKER) for key, value in row.items()}
                for row in rows]

    def test_oversize_history_redacts_the_secret_path(self):
        rows = self.rows(3000)
        text = self.bounded([rows])
        envelope = json.loads(text)
        self.assertEqual(envelope["metadata"]["completeness"], "partial")
        self.assert_no_leak(text)
        returned = envelope["data"][0]
        self.assertGreater(len(returned), 0)
        for row in returned:
            self.assertIn(self.MARKER, row["state"])
            self.assertIn("http://local-ha-mcp:9583/", row["state"])
        served = self.served([rows])
        self.assert_no_leak(served)
        self.assertIn(self.MARKER, json.loads(served)["data"][0][0]["state"])

    def test_fitting_and_oversize_histories_redact_alike(self):
        rows = self.rows(3000)
        fitting = json.loads(self.bounded([rows[:5]]))
        oversize = json.loads(self.bounded([rows]))
        self.assertIsInstance(fitting, list)
        self.assertEqual(set(oversize), {"success", "operation", "data", "warnings", "metadata"})
        # The same rows, the same marker in the same place, the same keys.
        self.assertEqual(oversize["data"][0][:5], fitting[0])
        self.assertEqual(fitting, json.loads(dump_json([rows[:5]])))
        self.assertEqual(fitting[0], self.redacted(rows[:5]))
        for row in fitting[0] + oversize["data"][0]:
            self.assertEqual(list(row), ["entity_id", "state", "last_changed"])
            self.assertEqual(row["state"].count(self.MARKER), 1)

    def test_prefix_and_continuation_are_those_of_the_redacted_rows(self):
        # A long secret shortens each row when redacted, a short one lengthens
        # it; either way the prefix is sized on the rows the reply carries.
        cases = (("shorter", self.secret, 1), ("longer", "SYNTH539" + secrets.token_hex(2), 4))
        budget = self.LIMIT - compatibility.HISTORY_ENVELOPE_RESERVE
        for name, secret, copies in cases:
            with self.subTest(redacted_rows=name):
                self.use(secret)
                rows = self.rows(3000, copies=copies)
                expected = self.redacted(rows)
                if name == "shorter":
                    self.assertLess(compact_size(expected), compact_size(rows))
                else:
                    self.assertGreater(compact_size(expected), compact_size(rows))
                envelope = json.loads(self.bounded([rows]))
                metadata = envelope["metadata"]
                returned = envelope["data"][0]
                count = len(returned)
                self.assertEqual(metadata["returned_states"], count)
                self.assertEqual(metadata["total_states"], 3000)
                # The largest prefix of the redacted rows that fits.
                self.assertEqual(returned, expected[:count])
                self.assertLessEqual(compact_size([expected[:count]]), budget)
                self.assertGreater(compact_size([expected[:count + 1]]), budget)
                following = expected[count]["last_changed"]
                self.assertEqual(metadata["cursor"], following)
                self.assertEqual(
                    metadata["continuation"],
                    {"tool": "get_history_slices",
                     "arguments": {"entity_id": "sensor.synthetic", "start": following}},
                )
                # Reading on from the cursor returns every row exactly once.
                rest = [row for row in expected if row["last_changed"] >= following]
                times = [row["last_changed"] for row in returned + rest]
                self.assertEqual(times, [row["last_changed"] for row in expected])
                self.assertEqual(len(set(times)), 3000)
                # Served: the dispatcher never has to cut the redacted reply.
                served = json.loads(self.served([rows]))
                self.assertNotIn("response_completeness", served)
                self.assertEqual(served["data"], [returned])
                self.assertEqual(
                    served["metadata"]["source_coverage"][0]["completeness"], "partial")
                self.assert_no_leak(json.dumps(served))

    def test_history_without_a_secret_is_byte_for_byte_unchanged(self):
        # No path configured, or one the history does not hold: both branches
        # render exactly today's bytes.
        fitting = [history_rows(5)]
        small = self.bounded(fitting, limit=compatibility.HISTORY_ENVELOPE_RESERVE + 200)
        full = self.bounded([history_rows(3000)])
        self.assertEqual(small, BASE_SMALL_OVERSIZE)
        self.assertEqual(hashlib.sha256(full.encode()).hexdigest(), BASE_FULL_OVERSIZE_SHA256)
        configured_fit = self.bounded(fitting)
        _hamcp288_secret_paths.reset()
        self.assertEqual(self.bounded(fitting), dump_json(fitting))
        self.assertEqual(self.bounded(fitting), configured_fit)
        self.assertEqual(
            self.bounded(fitting, limit=compatibility.HISTORY_ENVELOPE_RESERVE + 200),
            BASE_SMALL_OVERSIZE,
        )
        self.assertEqual(
            hashlib.sha256(self.bounded([history_rows(3000)]).encode()).hexdigest(),
            BASE_FULL_OVERSIZE_SHA256,
        )

    def test_a_secret_split_at_the_size_cut_is_not_leaked(self):
        # Each row ends with the head of the path and the next begins with
        # its tail, so wherever the prefix ends the path straddles the cut.
        head, tail = self.secret[:15], self.secret[15:]
        rows = history_rows(3000)
        for row in rows:
            row["state"] = f"{tail}-{row['state']}-{head}"
        text = self.bounded([rows])
        envelope = json.loads(text)
        self.assertEqual(envelope["metadata"]["completeness"], "partial")
        self.assert_no_leak(text)
        self.assert_no_leak(self.served([rows]))
        last = envelope["data"][0][-1]["state"]
        self.assertTrue(last.startswith(self.MARKER) and last.endswith(self.MARKER), last)

    def test_the_cursor_row_holding_the_secret_is_redacted(self):
        # The row the cursor is read from carries the path in its time.
        rows = history_rows(3000)
        for row in rows:
            row["last_changed"] += " " + url(self.secret)
        text = self.bounded([rows])
        self.assert_no_leak(text)
        metadata = json.loads(text)["metadata"]
        expected = self.redacted(rows)[metadata["returned_states"]]["last_changed"]
        self.assertIn(self.MARKER, metadata["cursor"])
        self.assertEqual(metadata["cursor"], expected)
        self.assertEqual(metadata["continuation"]["arguments"]["start"], expected)
        self.assert_no_leak(self.served([rows]))

    def test_every_string_of_the_oversize_reply_is_redacted(self):
        # The reply also echoes the requested entity_id, which is not a row:
        # a lowercase path is a valid object id, so the echo can carry it.
        self.use("private_synth539" + secrets.token_hex(8))
        entity_id = require_entity_id("sensor." + self.secret)
        rows = history_rows(3000)
        for row in rows:
            row["entity_id"] = entity_id
        text = self.bounded([rows], entity_id=entity_id)
        self.assert_no_leak(text)
        envelope = json.loads(text)
        redacted_id = "sensor." + self.MARKER
        self.assertEqual(envelope["metadata"]["continuation"]["arguments"]["entity_id"], redacted_id)
        self.assertEqual({row["entity_id"] for row in envelope["data"][0]}, {redacted_id})
        self.assert_no_leak(self.served([rows], entity_id=entity_id))

    def test_the_rendered_text_is_screened_as_well(self):
        # As dump_json does: a path that reaches the text past the per-value
        # pass is still redacted in the reply, not only by the dispatcher.
        rows = self.rows(3000)
        with patch.object(_hamcp288_secret_paths, "redact_tree", lambda value: value):
            text = self.bounded([rows])
        self.assert_no_leak(text)
        envelope = json.loads(text)
        self.assertEqual(envelope["metadata"]["completeness"], "partial")
        self.assertIn(self.MARKER, envelope["data"][0][0]["state"])

    def test_redaction_reaches_only_as_far_as_the_budget(self):
        # The secret path is configured in every deployment, so the cost of
        # an oversize history follows the reply, never the whole window:
        # each row is screened once when sized and once more in the reply.
        rows = self.rows(30_000)
        seen = []
        redact = _hamcp288_secret_paths.redact

        def counting(value):
            seen.append(value)
            return redact(value)

        with patch.object(_hamcp288_secret_paths, "redact", counting):
            text = self.bounded([rows])
        envelope = json.loads(text)
        returned = envelope["metadata"]["returned_states"]
        self.assertLess(returned, 3_000)
        per_row = 2 * len(rows[0])  # each key and each value
        self.assertLessEqual(len(seen), 2 * per_row * (returned + 1) + 64)
        self.assert_no_leak(text)

    def test_the_fit_is_exact_at_the_budget(self):
        # The row-by-row sum is the compact size of ``[rows]``: a history of
        # exactly the budget is returned whole, and one more character keeps
        # every row but the last.
        budget = min(compatibility.MAX_CHARS, self.LIMIT) - compatibility.HISTORY_ENVELOPE_RESERVE

        def size(value):
            return len(json.dumps(value, separators=(",", ":")))

        for count in (1, 2, 40):
            with self.subTest(rows=count):
                rows = history_rows(count)
                rows[-1]["state"] += "x" * (budget - size([rows]))
                self.assertEqual(size([rows]), budget)
                self.assertEqual(json.loads(self.bounded([rows])), [rows])
                rows[-1]["state"] += "x"
                envelope = json.loads(self.bounded([rows]))
                self.assertEqual(envelope["metadata"]["completeness"], "partial")
                self.assertEqual(envelope["data"], [rows[:-1]])


class DeviceConfigurationRefusalCodeTests(unittest.TestCase):
    """HAMCP-412 (HAAC-E027)."""

    def refusal(self, category):
        async def run():
            raise DeviceConfigurationRefusal(category)

        return json.loads(
            asyncio.run(
                run_structured(
                    "control_device_configuration", "synthetic", run,
                    metadata={"provider": "synthetic"}, response_limit=60_000,
                )
            )
        )

    def test_public_error_code_names_the_refusal(self):
        cases = {
            "device_configuration_not_config_category": "unsupported_operation",
            "device_configuration_state_changed": "stale_target_state",
            "device_configuration_entity_not_registered": "entity_not_found",
            "device_configuration_target_disabled": "configuration_conflict",
            "device_configuration_undo_unavailable": "rollback_not_available",
            "device_configuration_capacity_exhausted": "rate_limit_exceeded",
            "device_configuration_connector_authorization_required": "authorization_failure",
            "device_configuration_provider_contract_mismatch": "provider_unavailable",
        }
        for category, code in cases.items():
            with self.subTest(category=category):
                out = self.refusal(category)
                self.assertFalse(out["success"])
                self.assertEqual(out["error_code"], code)
                self.assertEqual(out["details"]["category"], category)
                self.assertEqual(
                    out["details"]["status"],
                    "provider_unavailable" if code == "provider_unavailable" else "refused",
                )

    def test_fan_spelling_maps_like_the_device_configuration_spelling(self):
        out = self.refusal("fan_not_config_category")
        self.assertEqual(out["details"]["category"], "device_configuration_not_config_category")
        self.assertEqual(out["error_code"], "unsupported_operation")

    def test_unlisted_category_stays_invalid_request(self):
        category = "device_configuration_operation_id_expired"
        self.assertNotIn(category, REFUSAL_CODES)
        out = self.refusal(category)
        self.assertEqual(out["error_code"], "invalid_request")
        self.assertEqual(out["details"]["status"], "refused")

    def test_every_mapped_code_is_an_existing_code(self):
        self.assertTrue(set(REFUSAL_CODES.values()) <= set(ErrorCode))


class BusyReadTests(unittest.TestCase):
    """HAMCP-413 (HAAC-E046); HAMCP-513: the shared read_busy (409) code."""

    def test_concurrent_read_is_a_retryable_busy_refusal(self):
        for error_type in (HistorySlicesError, IncidentLogsError):
            with self.subTest(error=error_type.__name__):
                code, message, retryable, details = map_exception(
                    error_type("read_in_progress")
                )
                self.assertEqual(code, ErrorCode.READ_BUSY)
                self.assertIs(retryable, True)
                self.assertIn("retry after it completes", message)
                self.assertEqual(details["reason"], "read_in_progress")
                self.assertIs(details["fallback_occurred"], False)

    def test_other_reasons_keep_their_codes(self):
        cases = (
            (HistorySlicesError, "history_route_unavailable", ErrorCode.PROVIDER_UNAVAILABLE),
            (HistorySlicesError, "history_unavailable", ErrorCode.ANALYSIS_UNAVAILABLE),
            (IncidentLogsError, "authority_unavailable", ErrorCode.PROVIDER_UNAVAILABLE),
            (IncidentLogsError, "sources_unavailable", ErrorCode.ANALYSIS_UNAVAILABLE),
        )
        for error_type, reason, expected in cases:
            with self.subTest(error=error_type.__name__, reason=reason):
                code, _message, _retryable, details = map_exception(error_type(reason))
                self.assertEqual(code, expected)
                self.assertEqual(details["reason"], reason)


class DelegatedNotAdmittedTests(unittest.IsolatedAsyncioTestCase):
    """HAMCP-408 (HAAC-E051)."""

    async def asyncTearDown(self):
        replace_dynamic_upstream_capabilities((), {})

    def refusal(self, body, app, core) -> dict:
        self.assertIs(tool_result(body)["isError"], True)
        payload = failure_payload(body)
        self.assertFalse(payload["retryable"])
        details = payload["details"]
        self.assertFalse(details["core_authority_acquired"])
        self.assertFalse(details["provider_dispatch_occurred"])
        self.assertFalse(details["upstream_attempted"])
        self.assertEqual(details["home_assistant_request_count"], 0)
        self.assertEqual(details["upstream_request_count"], 0)
        self.assertEqual(app.calls, [])
        self.assertEqual(core.acquired, [])
        return payload

    async def test_not_published_read_with_admitted_upstream_names_the_tool(self):
        replace_dynamic_upstream_capabilities(
            (), {"configured": True, "dynamically_exposed_count": 1}
        )
        self.assertTrue(delegated_tools_admitted())
        core = RecordingCore()
        gateway, app = gateway_for(core)
        payload = self.refusal(await call(gateway, "ha_get_state"), app, core)
        self.assertEqual(payload["error"], "DelegatedToolNotAdmitted")
        self.assertEqual(payload["error_code"], "provider_unavailable")
        self.assertEqual(payload["details"]["reason"], "delegated_tool_not_admitted")

    async def test_upstream_not_admitted_says_so(self):
        replace_dynamic_upstream_capabilities(
            (), {"configured": True, "dynamically_exposed_count": 0}
        )
        self.assertFalse(delegated_tools_admitted())
        core = RecordingCore()
        gateway, app = gateway_for(core)
        payload = self.refusal(await call(gateway, "ha_mcp__ha_get_state"), app, core)
        self.assertEqual(payload["error"], "UpstreamNotAdmitted")
        self.assertEqual(payload["details"]["reason"], "upstream_not_admitted")

    async def test_unreviewed_name_stays_unmapped_even_when_admitted(self):
        replace_dynamic_upstream_capabilities(
            (), {"configured": True, "dynamically_exposed_count": 1}
        )
        for name in ("ha_call_service", "ha_mcp__ha_call_service", "synthetic_unknown_tool"):
            with self.subTest(tool=name):
                self.assertNotIn(name, reviewed_delegated_read_names())
                core = RecordingCore()
                gateway, app = gateway_for(core)
                payload = self.refusal(await call(gateway, name), app, core)
                self.assertEqual(payload["error"], "CoreRequirementUnmapped")
                self.assertEqual(payload["error_code"], "unsupported_operation")

    def test_reviewed_names_are_reads_only(self):
        names = reviewed_delegated_read_names()
        self.assertIn("ha_get_state", names)
        self.assertIn("ha_mcp__ha_get_state", names)
        self.assertNotIn("ha_call_service", names)
        self.assertNotIn("ha_config_set_automation", names)


class DelegationHealthTests(unittest.TestCase):
    """HAMCP-414."""

    def tearDown(self):
        replace_dynamic_upstream_capabilities((), {})

    def delegation(self):
        snapshot = HealthRegistry().snapshot({"status": "not_checked"})
        return snapshot["provider_routing"]["standard_ha_mcp_delegation"]

    def test_follows_current_delegated_read_admission(self):
        replace_dynamic_upstream_capabilities(
            (), {"configured": True, "dynamically_exposed_count": 3}
        )
        self.assertEqual(self.delegation(), "available")
        replace_dynamic_upstream_capabilities(
            (), {"configured": True, "dynamically_exposed_count": 0}
        )
        self.assertEqual(self.delegation(), "unavailable")
        replace_dynamic_upstream_capabilities((), {"configured": False})
        self.assertEqual(self.delegation(), "unavailable")


class StaleObservationTests(unittest.IsolatedAsyncioTestCase):
    """HAMCP-409."""

    async def asyncTearDown(self):
        replace_dynamic_upstream_capabilities((), {})

    async def admitted(self):
        entry = policy_entry("ha_get_state")
        transport = SequencedDiscoveryTransport([catalog_tool(entry.upstream_name)], [])
        gateway = UpstreamReadGateway()
        gateway.configure(
            settings(), transport=transport, policy=policy(entry),
            admission_validator=lambda _catalog: None,
        )
        server = FastMCP("hamcp409-test")
        state = await gateway.initialize(server)
        return gateway, server, transport, state

    async def test_successful_discovery_is_current(self):
        _gateway, _server, _transport, state = await self.admitted()
        self.assertEqual(state["upstream_observation_status"], "current")
        self.assertEqual(state["upstream_observation_stale_fields"], [])
        self.assertIsNone(state["upstream_observation_stale_since"])

    async def test_failed_discovery_marks_kept_values_stale(self):
        gateway, server, transport, before = await self.admitted()
        transport.outcomes = ["timeout"]
        state = await gateway.initialize(server)
        self.assertEqual(state["last_discovery_failure_category"], "timeout")
        self.assertEqual(state["upstream_observation_status"], "stale")
        self.assertEqual(
            set(state["upstream_observation_stale_fields"]),
            {
                "observed_upstream_server_name",
                "observed_upstream_server_version",
                "observed_protocol_version",
                "observed_catalog_fingerprint",
                "upstream_advertised_tool_count",
                "observed_advertised_tool_count",
            },
        )
        since = state["upstream_observation_stale_since"]
        self.assertIsInstance(since, str)
        # The kept values are still reported, now marked stale.
        self.assertEqual(
            state["observed_upstream_server_version"],
            before["observed_upstream_server_version"],
        )
        transport.outcomes = ["connection_failed"]
        again = await gateway.initialize(server)
        self.assertEqual(again["upstream_observation_status"], "stale")
        self.assertEqual(again["upstream_observation_stale_since"], since)
        # The next successful discovery is current again.
        current = await gateway.initialize(server)
        self.assertEqual(current["upstream_observation_status"], "current")
        self.assertEqual(current["upstream_observation_stale_fields"], [])
        self.assertIsNone(current["upstream_observation_stale_since"])

    async def test_identity_observed_on_failure_leaves_only_counts_stale(self):
        gateway, _server, _transport, _state = await self.admitted()
        with gateway._lock:
            gateway._mark_observation_stale_locked(identity_observed=True)
            state = dict(gateway._state)
        self.assertEqual(state["upstream_observation_status"], "stale")
        self.assertEqual(
            set(state["upstream_observation_stale_fields"]),
            {
                "observed_catalog_fingerprint",
                "upstream_advertised_tool_count",
                "observed_advertised_tool_count",
            },
        )

    async def test_never_observed_stays_not_observed(self):
        entry = policy_entry("ha_get_state")
        transport = SequencedDiscoveryTransport(
            [catalog_tool(entry.upstream_name)], ["timeout"]
        )
        gateway = UpstreamReadGateway()
        gateway.configure(
            settings(), transport=transport, policy=policy(entry),
            admission_validator=lambda _catalog: None,
        )
        state = await gateway.initialize(FastMCP("hamcp409-never"))
        self.assertEqual(state["last_discovery_failure_category"], "timeout")
        self.assertEqual(state["upstream_observation_status"], "not_observed")
        self.assertEqual(state["upstream_observation_stale_fields"], [])
        self.assertIsNone(state["upstream_observation_stale_since"])


def tearDownModule():
    _hamcp288_secret_paths.reset()


if __name__ == "__main__":
    unittest.main()
