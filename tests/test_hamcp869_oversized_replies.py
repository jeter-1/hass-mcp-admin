"""HAMCP-869: an oversized structured reply keeps what fits and says what it cut.

Synthetic data only.
"""

import json
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "hass_mcp_engineering_beta"))

from ha_mcp_engineering.errors import ErrorCode, GovernanceError  # noqa: E402
from ha_mcp_engineering.models.responses import (  # noqa: E402
    SuccessResponse,
    dump_json_with_truncation,
)
from ha_mcp_engineering.providers import dispatch  # noqa: E402
from ha_mcp_engineering.tools import compatibility  # noqa: E402

DATA_LOST = "could not be split"


def envelope(data, **extra):
    return {"operation": "get_server_health", "success": True, "data": data,
            "warnings": [], "metadata": {}, "request_id": "r1", **extra}


def bound(value, limit=8_000, **kwargs):
    rendered, truncated = dump_json_with_truncation(value, limit, **kwargs)
    assert len(rendered) <= limit
    return json.loads(rendered), truncated


def rows(count, prefix="row"):
    return {f"{prefix}_{index:04d}": "x" * 20 for index in range(count)}


class SplitDataTests(unittest.TestCase):
    def test_sections_that_fit_survive_and_the_cut_is_named(self):
        data = {"small": {"state": "ok"}, "large": {"blob": "y" * 20_000},
                "middle": {"note": "z" * 500}}
        reply, truncated = bound(envelope(data))
        self.assertTrue(truncated)
        self.assertEqual(reply["data"]["small"], {"state": "ok"})
        self.assertEqual(reply["data"]["middle"], {"note": "z" * 500})
        self.assertIn("/data/large/blob", reply["response_completeness"]["omitted_paths"])

    def test_many_scalar_keys_directly_under_data_keep_some(self):
        reply, _ = bound(envelope(rows(4_000)))
        self.assertGreater(len(reply["data"]), 50)
        marker = reply["response_completeness"]
        self.assertEqual(marker["omitted_path_count"] + len(reply["data"]), 4_000)
        self.assertFalse(marker["omitted_paths_complete"])
        self.assertTrue(marker["omitted_data_only"])
        self.assertFalse(any(DATA_LOST in item for item in reply["warnings"]))

    def test_small_data_pieces_go_before_the_envelope_entries(self):
        value = envelope({f"k{index:04d}": 1 for index in range(3_000)})
        value["warnings"] = ["a warning " * 30]
        value["metadata"] = {"provider": "engineering"}
        reply, _ = bound(value)
        for key in ("operation", "success", "warnings", "metadata", "request_id"):
            self.assertEqual(reply[key], value[key])
        self.assertGreater(len(reply["data"]), 50)

    def test_one_wrapper_over_many_entries_keeps_some(self):
        for data in ({"entities": rows(500)}, {"entities": rows(500), "count": 500}):
            with self.subTest(keys=len(data)):
                reply, _ = bound(envelope(data))
                self.assertGreater(len(reply["data"]["entities"]), 50)

    def test_a_large_section_under_one_of_several_keys_is_split(self):
        data = {"a": rows(30, "a"), "b": rows(30, "b"), "c": rows(60, "c")}
        reply, _ = bound(envelope(data), limit=5_000)
        self.assertGreater(len(reply["data"]["c"]), 0)
        self.assertGreater(len(reply["data"]["a"]), 0)

    def test_a_wide_nested_section_is_left_out_whole(self):
        data = {"wide": rows(200), "other": rows(200, "o")}
        reply, _ = bound(envelope(data), limit=8_000)
        self.assertEqual(
            [name for name in ("wide", "other") if name in reply["data"]],
            [name for name in ("wide", "other")
             if len(reply["data"].get(name, {})) == 200],
        )

    def test_one_indivisible_value_is_marked_and_warned(self):
        for data in ("q" * 20_000, {"only": "q" * 20_000}):
            with self.subTest(type=type(data).__name__):
                reply, truncated = bound(envelope(data))
                self.assertTrue(truncated)
                self.assertFalse(reply.get("data"))
                self.assertTrue(reply["response_completeness"]["truncated"])
                self.assertTrue(any(DATA_LOST in item for item in reply["warnings"]))

    def test_bare_replies_are_not_split_below_their_keys(self):
        reply, _ = bound({"outer": rows(20), "big": {"inner": "y" * 20_000}})
        self.assertNotIn("big", reply)
        self.assertEqual(len(reply["outer"]), 20)

    def test_a_bare_reply_data_key_is_not_split(self):
        reply, _ = bound({"data": {"big": "y" * 20_000, "small": 1}, "other": 1})
        self.assertNotIn("data", reply)

    def test_a_small_section_holding_a_kept_value_is_split(self):
        data = {"wanted": {"note": "w" * 6_000},
                "mixed": {"kept": "k" * 850, "dropped": "d" * 1_000}}
        reply, _ = bound(envelope(data), keep_last={
            ("data", "wanted"), ("data", "mixed", "kept")})
        self.assertEqual(sorted(reply["data"]["mixed"]), ["kept"])
        self.assertIn("wanted", reply["data"])

    def test_a_reply_within_the_limit_is_unchanged(self):
        value = envelope({"a": 1})
        rendered, truncated = dump_json_with_truncation(value, 8_000)
        self.assertFalse(truncated)
        self.assertEqual(rendered, json.dumps(value, indent=2))

    def test_keep_last_paths_are_left_out_after_the_others(self):
        data = {"wanted": {"note": "w" * 3_000}, "other": {"note": "o" * 2_500},
                "mixed": {"kept": "k" * 2_000, "dropped": "d" * 1_500}}
        reply, _ = bound(envelope(data), limit=6_500, keep_last={
            ("data", "wanted"), ("data", "mixed", "kept")})
        self.assertEqual(sorted(reply["data"]["wanted"]), ["note"])
        self.assertEqual(sorted(reply["data"]["mixed"]), ["kept"])


EARLIER = {
    "truncated": True, "reason": "response_size_limit",
    "notice": "... [truncated at 100 chars]", "limit_chars": 100,
    "original_chars": 90_000, "omitted_paths": ["/data/gone"],
    "omitted_path_count": 1, "omitted_paths_complete": True,
    "approval_disclosures_complete": False,
}


class EarlierMarkerTests(unittest.TestCase):
    def test_the_general_bound_keeps_an_earlier_marker(self):
        reply, _ = bound(envelope({"big": "y" * 20_000, "s": 1},
                                  response_completeness=dict(EARLIER)))
        marker = reply["response_completeness"]
        self.assertEqual(marker["omitted_paths"], ["/data/gone", "/data/big"])
        self.assertEqual(marker["omitted_path_count"], 2)
        self.assertEqual(marker["original_chars"], 90_000)

    def test_the_paged_list_keeps_an_earlier_marker(self):
        value = envelope({"items": [{"n": "y" * 100} for _ in range(200)]},
                         response_completeness=dict(EARLIER))
        reply, _ = bound(value)
        marker = reply["response_completeness"]
        self.assertEqual(marker["projection"], "list_first_page")
        self.assertEqual(marker["omitted_paths"], ["/data/gone"])
        self.assertEqual(marker["omitted_path_count"], 1)

    def test_a_marker_that_is_not_ours_is_not_merged(self):
        for foreign in (
            {**EARLIER, "surprise": "x"},
            {**EARLIER, "omitted_paths": "/data/gone"},
            {**EARLIER, "omitted_paths": ["/data/g"] * 17},
            {**EARLIER, "truncated": "yes"},
        ):
            reply, _ = bound(envelope({"big": "y" * 20_000, "s": 1},
                                      response_completeness=foreign))
            self.assertEqual(reply["response_completeness"]["omitted_paths"], ["/data/big"])

    def test_a_bare_reply_marker_is_never_merged(self):
        reply, _ = bound({"big": "y" * 20_000, "s": 1, "response_completeness": dict(EARLIER)})
        self.assertEqual(reply["response_completeness"]["omitted_paths"], ["/big"])


class DispatcherTests(unittest.IsolatedAsyncioTestCase):
    async def execute(self, reply, limit=60_000):
        with patch.object(dispatch, "direct_ha_exception_for_tool", return_value=True):
            return json.loads(await dispatch.CANONICAL_DISPATCHER.execute(
                "get_history", lambda: reply, arguments={}, response_limit=limit))

    async def test_a_cut_reply_stays_marked_and_partial(self):
        inner = json.dumps(envelope({"kept": 1}, response_completeness=dict(EARLIER)))
        reply = await self.execute(inner)
        self.assertEqual(reply["response_completeness"], EARLIER)
        self.assertEqual(reply["metadata"]["source_coverage"][0]["completeness"], "partial")
        self.assertNotIn("response_completeness", reply["metadata"])

    async def test_a_cut_failure_still_says_it_was_cut(self):
        inner = json.dumps({
            "operation": "get_history", "success": False,
            "error_code": ErrorCode.PROVIDER_ERROR.value, "details": {},
            "response_completeness": dict(EARLIER),
        })
        reply = await self.execute(inner)
        self.assertFalse(reply["success"])
        self.assertEqual(reply["response_completeness"], EARLIER)

    async def test_a_bare_upstream_marker_does_not_pass_as_ours(self):
        reply = await self.execute(json.dumps({"rows": [], "response_completeness": dict(EARLIER)}))
        self.assertNotIn("response_completeness", reply)

    async def test_an_uncut_reply_has_no_marker(self):
        reply = await self.execute(json.dumps(envelope({"kept": 1})))
        self.assertNotIn("response_completeness", reply)
        self.assertEqual(reply["metadata"]["source_coverage"][0]["completeness"], "complete")


class HealthTests(unittest.IsolatedAsyncioTestCase):
    async def test_full_health_leaves_the_compact_facts_until_last(self):
        limit = compatibility.SETTINGS.response_size_limit
        snapshot = {
            "server": {"name": "s" * (limit // 2)},
            "f3_detail": {"blob": "f" * (limit // 3)},
            "governance": {"enabled": True, "history": "h" * (limit // 3)},
        }

        async def fake(*_, **__):
            return dict(snapshot)

        with patch.object(compatibility.HEALTH, "async_snapshot", fake):
            reply = json.loads(await compatibility.get_server_health(check_ha=False))
        self.assertIn("name", reply["data"]["server"])
        self.assertTrue(reply["data"]["governance"]["enabled"])
        self.assertNotIn("history", reply["data"]["governance"])


class PagedFallbackTests(unittest.TestCase):
    def test_a_refused_page_leaves_the_earlier_marker_for_the_general_bound(self):
        value = envelope({"items": [{"n": "y" * 20_000}], "s": 1},
                         response_completeness=dict(EARLIER))
        reply, _ = bound(value)
        self.assertEqual(reply["response_completeness"]["omitted_paths"][0], "/data/gone")
        self.assertNotIn("projection", reply["response_completeness"])

    def test_a_cut_outside_the_data_is_not_called_data_only(self):
        value = envelope({f"k{index:02d}": "v" * 400 for index in range(40)})
        value["metadata"] = {"note": "m" * 9_000}
        reply, _ = bound(value)
        self.assertFalse(reply["response_completeness"]["omitted_data_only"])


class ConfigurationReadTests(unittest.IsolatedAsyncioTestCase):
    """_bound_config re-bounds the configuration even when >16 keys were cut."""

    async def test_many_omitted_keys_still_return_a_cut_configuration(self):
        body = {f"key_{index:02d}": "v" * 4_000 for index in range(40)}
        for operation in ("get_automation_config", "get_script_config"):
            with self.subTest(operation=operation):
                limit = compatibility.SETTINGS.response_size_limit
                reply = SuccessResponse(
                    operation=operation, summary="s", data=body,
                    metadata={"automation_id": "synthetic"},
                ).to_json(limit)
                marker = json.loads(reply)["response_completeness"]
                self.assertGreater(marker["omitted_path_count"], 16)
                bounded = json.loads(await compatibility._bound_config(
                    reply, body, operation, "s", {}))
                self.assertTrue(bounded["success"])
                self.assertGreater(
                    len([key for key in bounded["data"] if key.startswith("key_")]), 1)
                self.assertFalse(any(DATA_LOST in item for item in bounded["warnings"]))

    async def test_a_configuration_left_out_whole_drops_the_data_warning(self):
        limit = compatibility.SETTINGS.response_size_limit
        body = {"a": "v" * (limit - 7_000)}
        value = envelope({"only": "q" * limit})
        reply, _ = dump_json_with_truncation(value, limit)
        bounded = json.loads(await compatibility._bound_config(
            reply, body, "get_script_config", "s", {}))
        self.assertEqual(bounded["data"], body)
        self.assertFalse(any(DATA_LOST in item for item in bounded["warnings"]))


if __name__ == "__main__":
    unittest.main()
