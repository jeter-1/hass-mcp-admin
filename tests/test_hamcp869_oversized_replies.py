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
    earlier_marker,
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


class SplitReviewTests(unittest.TestCase):
    """agy r1 on #807: F2, F3, F6, F7."""

    def test_flipping_data_only_never_passes_the_limit(self):
        earlier = {**EARLIER, "omitted_paths": [f"/data/g{i}" for i in range(16)],
                   "omitted_path_count": 20, "omitted_paths_complete": False,
                   "omitted_data_only": True}
        for limit in range(560, 1_400):
            rendered, _ = dump_json_with_truncation(
                envelope({"s": 1}, response_completeness=dict(earlier),
                         extra="e" * 2_000), limit)
            self.assertLessEqual(len(rendered), limit, limit)
            marker = json.loads(rendered)["response_completeness"]
            if "original_chars" in marker and "extra" not in json.loads(rendered):
                self.assertFalse(marker.get("omitted_data_only", False), limit)

    def test_a_receipt_fact_in_data_does_not_lift_the_key_cap(self):
        reply, _ = bound(envelope(
            {"status": "ok", "wide": rows(200), "other": rows(200, "o")}))
        for name in ("wide", "other"):
            self.assertIn(len(reply["data"].get(name, {})), (0, 200))

    def test_a_receipt_fact_in_data_keeps_the_wrapper_split(self):
        reply, _ = bound(envelope({"status": "ok", "entities": rows(500)}))
        self.assertGreater(len(reply["data"]["entities"]), 50)

    def test_the_datas_own_small_entries_outlast_the_split_entries(self):
        notes = {"file": "a.yaml", "limitations": ["first limit", "second limit"],
                 "redaction": {"redacted_field_count": 1}, "found": True}
        data = {"value": {f"k{i:04d}": 1 for i in range(3_000)}, **notes}
        reply, _ = bound(envelope(data))
        for key, item in notes.items():
            self.assertEqual(reply["data"].get(key), item, key)
        self.assertGreater(len(reply["data"]["value"]), 50)

    def test_an_indivisible_value_under_a_wrapper_is_warned(self):
        reply, _ = bound(envelope({"wrapper": {"only": "q" * 20_000}}))
        self.assertTrue(any(DATA_LOST in item for item in reply["warnings"]))

    def test_the_data_warning_is_not_removed_to_fit(self):
        for limit in range(500, 1_200, 7):
            value = envelope({"only": "q" * 20_000}, summary="short")
            value["metadata"] = {"provider": "eng", "big": "m" * 500}
            rendered, _ = dump_json_with_truncation(value, limit)
            reply = json.loads(rendered)
            self.assertLessEqual(len(rendered), limit)
            if "original_chars" in reply["response_completeness"]:
                self.assertTrue(
                    any(DATA_LOST in item for item in reply.get("warnings", [])), limit)

    def test_a_null_warnings_entry_does_not_break_the_bound(self):
        value = envelope({"only": "q" * 20_000})
        value["warnings"] = None
        reply, _ = bound(value)
        self.assertTrue(any(DATA_LOST in item for item in reply["warnings"]))


PAGE = {
    "truncated": True, "reason": "response_size_limit", "completeness": "partial",
    "projection": "list_first_page", "list_path": "/data/items",
    "returned_count": 41, "omitted_count": 159, "total_count": 200,
    "notice": "n", "limit_chars": 100, "original_chars": 90_000,
}


def house_snapshot():
    """A made-up health snapshot at the size of a large house."""
    facts = {"server_status": "ok", "ha_connectivity": {"reachable": True}}
    return {**facts,
            "providers": {f"provider_{i:02d}": {"notes": "n" * 1_500} for i in range(40)},
            "plans": {f"plan_{i:03d}": {"state": "applied"} for i in range(450)},
            "tasks": [{"task": f"task_{i:03d}"} for i in range(350)]}


class HouseSizeTests(unittest.TestCase):
    def test_a_house_size_reply_keeps_its_facts_and_stays_bounded(self):
        reply, _ = bound(envelope(house_snapshot()), limit=60_000)
        self.assertEqual(reply["data"]["server_status"], "ok")
        self.assertIn("ha_connectivity", reply["data"])
        self.assertTrue(reply["response_completeness"]["omitted_paths"])


class MergeReviewTests(unittest.TestCase):
    """agy r1 on #807: F4, F5, F8."""

    def test_a_second_page_adds_to_the_first(self):
        value = envelope({"items": [{"n": "y" * 200} for _ in range(41)]},
                         response_completeness=dict(PAGE))
        reply, _ = bound(value, limit=5_000)
        marker = reply["response_completeness"]
        kept = len(reply["data"]["items"])
        self.assertEqual(marker["returned_count"], kept)
        self.assertEqual(marker["omitted_count"], 200 - kept)
        self.assertEqual(marker["original_chars"], 90_000)
        self.assertEqual(marker["total_count"], 200)
        self.assertIn(f"first {kept} of 200", marker["notice"])
        # The same list: nothing new is unlisted or unknown.
        self.assertTrue(marker.get("omitted_paths_complete", True))
        self.assertNotIn("/data/items", marker.get("omitted_paths", []))

    def test_a_second_page_of_another_list_is_not_called_complete(self):
        value = envelope({"rows": [{"n": "y" * 200} for _ in range(100)]},
                         response_completeness=dict(PAGE))
        reply, _ = bound(value, limit=5_000)
        marker = reply["response_completeness"]
        self.assertEqual(marker["list_path"], "/data/rows")
        self.assertIn("/data/items", marker["omitted_paths"])
        self.assertFalse(marker["omitted_paths_complete"])
        kept = len(reply["data"]["rows"])
        self.assertEqual(marker["omitted_count"], 100 - kept)
        self.assertNotIn("total_count", marker)
        self.assertIn(f"first {kept} of 100", marker["notice"])

    def test_a_second_list_keeps_the_path_cap(self):
        earlier = {**PAGE, "omitted_paths": [f"/data/g{i}" for i in range(16)],
                   "omitted_path_count": 16}
        reply, _ = bound(envelope({"rows": [{"n": "y" * 200} for _ in range(100)]},
                                  response_completeness=earlier), limit=5_000)
        marker = reply["response_completeness"]
        self.assertEqual(len(marker["omitted_paths"]), 16)
        self.assertEqual(marker["omitted_path_count"], 17)
        self.assertFalse(marker["omitted_paths_complete"])

    def test_a_list_removed_past_the_path_cap_drops_its_counts(self):
        earlier = {**PAGE, "omitted_paths": [f"/data/g{i}" for i in range(16)],
                   "omitted_path_count": 16}
        reply, _ = bound(envelope({"items": [{"n": "y" * 20_000}], "keep": "ok"},
                                  response_completeness=earlier))
        marker = reply["response_completeness"]
        self.assertNotIn("items", reply["data"])
        self.assertNotIn("/data/items", marker["omitted_paths"])
        for key in ("projection", "list_path", "returned_count", "omitted_count",
                    "total_count"):
            self.assertNotIn(key, marker)

    def test_a_list_removed_as_the_17th_path_drops_its_counts(self):
        data = {f"k{i:02d}": "x" * 1_000 for i in range(16)}
        data.update(items=[{"n": "y" * 500}], keep="ok")
        reply, _ = bound(envelope(data, response_completeness=dict(PAGE)),
                         limit=1_200)
        marker = reply["response_completeness"]
        self.assertNotIn("items", reply["data"])
        self.assertEqual(marker["omitted_path_count"], 17)
        self.assertNotIn("/data/items", marker["omitted_paths"])
        for key in ("projection", "list_path", "returned_count", "omitted_count",
                    "total_count"):
            self.assertNotIn(key, marker)

    def test_incomplete_earlier_paths_never_claim_data_only(self):
        earlier = {**PAGE, "omitted_paths": ["/data/a"], "omitted_path_count": 20,
                   "omitted_paths_complete": False}
        cases = {
            "no new page": ({"big": "y" * 20_000, "s": 1}, 8_000),
            "same list": ({"items": [{"n": "y" * 200} for _ in range(100)]}, 5_000),
            "another list": ({"rows": [{"n": "y" * 200} for _ in range(100)]}, 5_000),
        }
        for name, (data, limit) in cases.items():
            with self.subTest(name):
                reply, _ = bound(envelope(data, response_completeness=dict(earlier)),
                                 limit=limit)
                self.assertIs(
                    reply["response_completeness"].get("omitted_data_only"), False)

    def test_the_data_itself_counts_as_under_data(self):
        earlier = {**PAGE, "omitted_paths": ["/data"], "omitted_path_count": 1,
                   "omitted_paths_complete": True}
        reply, _ = bound(envelope({"rows": [{"n": "y" * 200} for _ in range(100)]},
                                  response_completeness=earlier), limit=5_000)
        self.assertTrue(reply["response_completeness"]["omitted_data_only"])

    def test_a_list_outside_the_data_is_not_called_data_only(self):
        earlier = {**PAGE, "list_path": "/items", "omitted_paths": [],
                   "omitted_path_count": 0, "omitted_paths_complete": True}
        reply, _ = bound(envelope({"rows": [{"n": "y" * 200} for _ in range(100)]},
                                  response_completeness=earlier), limit=5_000)
        self.assertFalse(reply["response_completeness"]["omitted_data_only"])

    def test_a_receipt_never_reports_less_than_it_was_given(self):
        for operation, data in (("get_logbook", []), ("apply_change_plan", {})):
            with self.subTest(operation=operation):
                value = {"operation": operation, "success": True, "data": data,
                         "metadata": {"status": "z" * 5_000},
                         "response_completeness": {**EARLIER, "original_chars": 100}}
                reply, _ = bound(value, limit=900)
                self.assertGreater(
                    reply["response_completeness"]["original_chars"], 5_000)

    def test_a_second_list_claims_data_only_only_when_it_can(self):
        for earlier in (
            {**PAGE, "omitted_paths": ["/metadata"], "omitted_path_count": 1,
             "omitted_paths_complete": True},
            {**PAGE, "omitted_paths": ["/data/a"], "omitted_path_count": 20,
             "omitted_paths_complete": False},
        ):
            with self.subTest(earlier=earlier["omitted_paths"]):
                reply, _ = bound(envelope(
                    {"rows": [{"n": "y" * 200} for _ in range(100)]},
                    response_completeness=earlier), limit=5_000)
                self.assertFalse(
                    reply["response_completeness"]["omitted_data_only"])

    def test_a_carried_data_only_flag_stays_true_to_the_cut(self):
        earlier = {**EARLIER, "omitted_data_only": True}
        value = envelope({"s": 1}, response_completeness=earlier,
                         metadata={"note": "m" * 20_000})
        reply, _ = bound(value)
        self.assertNotIn("note", reply.get("metadata", {}))
        self.assertFalse(reply["response_completeness"]["omitted_data_only"])

    def test_a_receipt_never_copies_a_foreign_marker(self):
        foreign = {**EARLIER, "surprise": "x", "omitted_paths": ["/spoof"]}
        for operation, data in (("get_logbook", []), ("apply_change_plan", {})):
            with self.subTest(operation=operation):
                reply, _ = bound(
                    {"operation": operation, "success": True, "data": data,
                     "metadata": {"status": "z" * 5_000},
                     "response_completeness": dict(foreign)}, limit=900)
                self.assertNotIn("omitted_paths", reply["response_completeness"])

    def test_a_removed_list_drops_its_page_counts(self):
        value = envelope({"items": [{"n": "y" * 20_000}], "keep": "ok"},
                         response_completeness=dict(PAGE))
        reply, _ = bound(value)
        marker = reply["response_completeness"]
        self.assertNotIn("items", reply["data"])
        for key in ("projection", "list_path", "returned_count", "omitted_count",
                    "total_count"):
            self.assertNotIn(key, marker)
        self.assertIn("/data/items", marker["omitted_paths"])

    def test_an_earlier_marker_without_paths_is_incomplete(self):
        reply, _ = bound(envelope(
            {"big": "y" * 20_000, "s": 1},
            response_completeness={"truncated": True, "notice": "n"}))
        marker = reply["response_completeness"]
        self.assertFalse(marker["omitted_paths_complete"])
        self.assertFalse(marker["omitted_data_only"])

    def test_sixteen_paths_are_the_most(self):
        earlier = {**EARLIER, "omitted_paths": [f"/data/g{i}" for i in range(16)],
                   "omitted_path_count": 16}
        reply, _ = bound(envelope({"big": "y" * 20_000, "s": 1},
                                  response_completeness=earlier))
        marker = reply["response_completeness"]
        self.assertEqual(len(marker["omitted_paths"]), 16)
        self.assertEqual(marker["omitted_path_count"], 17)
        self.assertFalse(marker["omitted_paths_complete"])

    def test_marker_validation(self):
        self.assertIsNotNone(earlier_marker(
            envelope({}, response_completeness=dict(EARLIER))))
        missing = {key: item for key, item in EARLIER.items() if key != "truncated"}
        no_count = {key: item for key, item in EARLIER.items()
                    if key != "omitted_path_count"}
        for foreign in (
            {**EARLIER, "truncated": False}, missing, no_count,
            {**EARLIER, "omitted_paths": [123]},
            {**EARLIER, "omitted_paths": ["/data/ok", None], "omitted_path_count": 2},
            {**EARLIER, "omitted_path_count": 0},
            {**EARLIER, "original_chars": -1},
            {**EARLIER, "retrieval": [{}, {}, {}]},
            {**EARLIER, "retrieval": ["x"]},
        ):
            with self.subTest(foreign=foreign):
                self.assertIsNone(earlier_marker(
                    envelope({}, response_completeness=foreign)))

    def test_a_receipt_keeps_earlier_omissions_when_they_fit(self):
        for operation, data in (("get_logbook", []), ("apply_change_plan", {})):
            with self.subTest(operation=operation):
                value = {"operation": operation, "success": True, "data": data,
                         "metadata": {"status": "z" * 5_000},
                         "response_completeness": dict(EARLIER)}
                reply, _ = bound(value, limit=900)
                marker = reply["response_completeness"]
                self.assertEqual(marker["omitted_paths"], ["/data/gone"])
                self.assertFalse(marker["omitted_paths_complete"])
                self.assertFalse(marker["omitted_data_only"])
                self.assertEqual(marker["original_chars"], 90_000)

    def test_a_receipt_sheds_earlier_omissions_before_it_fails(self):
        earlier = {**EARLIER, "omitted_paths": ["/data/" + "p" * 2_000]}
        for operation, data in (("get_logbook", []), ("apply_change_plan", {})):
            with self.subTest(operation=operation):
                value = {"operation": operation, "success": True, "data": data,
                         "metadata": {"status": "z" * 5_000},
                         "response_completeness": dict(earlier)}
                reply, _ = bound(value, limit=900)
                marker = reply["response_completeness"]
                self.assertTrue(marker["truncated"])
                self.assertNotIn("omitted_paths", marker)

    def test_incomplete_paths_do_not_claim_a_data_only_cut(self):
        earlier = {**EARLIER, "omitted_paths_complete": False}
        reply, _ = bound(envelope({"big": "y" * 20_000, "s": 1},
                                  response_completeness=earlier))
        self.assertFalse(reply["response_completeness"].get("omitted_data_only", False))


def lost_outside_data(before, after):
    """Paths outside ``data`` that the input had and the reply does not."""
    lost = []

    def walk(one, two, path):
        for key, item in one.items():
            if not path and key in ("data", "response_completeness"):
                continue
            if key not in two:
                lost.append((*path, key))
            elif isinstance(item, dict):
                walk(item, two[key], (*path, key))

    walk(before, after, ())
    return lost


def follow(value, pointer):
    for part in pointer.lstrip("/").split("/"):
        value = value[part.replace("~1", "/").replace("~0", "~")]
    return value


class TwoBoundTableTests(unittest.TestCase):
    """Ruling on #807, condition 6: what a twice-bounded marker may claim."""

    LIMITS = (1_024, 1_200, 1_600, 2_500, 4_000, 8_000, 20_000)

    def check(self, original, rendered, limit):
        reply = json.loads(rendered)
        marker = reply.get("response_completeness")
        if marker is None:
            return
        self.assertLessEqual(len(rendered), limit)
        paths = marker.get("omitted_paths", [])
        self.assertLessEqual(len(paths), 16)
        if paths:
            self.assertGreaterEqual(marker["omitted_path_count"], len(paths))
        if "list_path" in marker:
            self.assertEqual(marker["returned_count"],
                             len(follow(reply, marker["list_path"])))
        if marker.get("omitted_data_only"):
            for path in [*paths, *filter(None, [marker.get("list_path")])]:
                self.assertTrue(path == "/data" or path.startswith("/data/"), path)
            self.assertEqual(lost_outside_data(original, reply), [])

    def test_the_table(self):
        listed = [{"n": "y" * 200} for _ in range(100)]
        shapes = {
            "map": {f"k{i:03d}": "v" * 90 for i in range(300)},
            "list": {"items": listed, "count": 100},
            "list and keys": {"items": listed[:8], **{
                f"k{i:02d}": "x" * 1_000 for i in range(20)}},
            "wrapper": {"entities": {f"e{i:04d}": 1 for i in range(2_000)},
                        "limitations": ["a", "b"]},
            "one value": {"only": "q" * 40_000},
        }
        seen = 0
        for name, data in shapes.items():
            original = envelope(data, metadata={"note": "m" * 700})
            for first in self.LIMITS[1:]:
                once = json.loads(dump_json_with_truncation(original, first)[0])
                # What the dispatcher adds before it bounds the reply again.
                again = {**once, "metadata": {
                    **once.get("metadata", {}), "routing": {"p": "r" * 900}}}
                before = {**original, "metadata": {
                    **original["metadata"], "routing": {"p": "r" * 900}}}
                for second in (limit for limit in self.LIMITS if limit <= first):
                    with self.subTest(shape=name, first=first, second=second):
                        rendered, cut = dump_json_with_truncation(again, second)
                        seen += cut
                        self.check(before, rendered, second)
        # Hand-made first markers: shapes the first bound does not reach here.
        full = [f"/data/g{i}" for i in range(16)]
        markers = {
            "page": PAGE,
            "page, full paths": {**PAGE, "omitted_paths": full,
                                 "omitted_path_count": 16},
            "page, outside data": {**PAGE, "omitted_paths": ["/metadata"],
                                   "omitted_path_count": 1,
                                   "omitted_paths_complete": True},
            "page, incomplete": {**PAGE, "omitted_paths": ["/data/a"],
                                 "omitted_path_count": 20,
                                 "omitted_paths_complete": False},
            "data only": {**EARLIER, "omitted_data_only": True},
        }
        # A page marker only means something beside the list it names.
        paged = {name: data for name, data in shapes.items() if "items" in data}
        paged["two lists"] = {"items": listed[:2], "rows": listed}
        for name, data in paged.items():
            for label, marker in markers.items():
                if "list_path" in marker:
                    marker = {**marker, "returned_count": len(data["items"])}
                value = envelope(data, metadata={"note": "m" * 700},
                                 response_completeness=dict(marker))
                for limit in self.LIMITS:
                    with self.subTest(shape=name, marker=label, limit=limit):
                        rendered, _ = dump_json_with_truncation(value, limit)
                        self.check(value, rendered, limit)
        self.assertGreater(seen, 50)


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

    async def test_a_metadata_key_cannot_inject_a_marker(self):
        for planted in ({"spoof": "yes"}, 123):
            with self.subTest(planted=planted):
                reply = await self.execute(json.dumps({
                    **envelope({"kept": 1}),
                    "metadata": {"\x00response_completeness": planted}}))
                self.assertTrue(reply["success"])
                self.assertNotIn("response_completeness", reply)

    async def test_a_standard_reply_cannot_inject_a_marker(self):
        payload = json.dumps({**envelope({"ok": 1}), "operation": "call_service",
                              "metadata": {"\x00response_completeness": {"spoof": 1}}})

        async def standard(*_):
            return dispatch.ProviderResult(
                provider_id="standard_ha_mcp", capability=None,
                completeness=dispatch.ProviderCompleteness.COMPLETE, data=payload)

        route = dispatch.routing_for_tool("get_history")
        route = type(route)(**{**route.__dict__,
                               "route": dispatch.CapabilityRoute.STANDARD_MCP_PREFERRED})
        with patch.object(dispatch, "routing_for_tool", return_value=route), \
                patch.object(dispatch.CANONICAL_DISPATCHER, "_standard", standard), \
                patch.object(dispatch, "_routing_metadata", return_value={}):
            reply = json.loads(await dispatch.CANONICAL_DISPATCHER.execute(
                "get_history", lambda: None, arguments={}, response_limit=60_000))
        self.assertTrue(reply["success"])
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

    async def test_a_cut_reaching_outside_the_data_is_refused(self):
        limit = compatibility.SETTINGS.response_size_limit
        body = {f"key_{index:02d}": "v" * 4_000 for index in range(40)}
        value = envelope(body)
        value["metadata"] = {"note": "m" * limit}
        reply, _ = dump_json_with_truncation(value, limit)
        marker = json.loads(reply)["response_completeness"]
        self.assertFalse(marker["omitted_paths_complete"])
        self.assertFalse(marker["omitted_data_only"])
        bounded = json.loads(await compatibility._bound_config(
            reply, body, "get_script_config", "s", {}))
        self.assertFalse(bounded["success"])
        self.assertFalse(compatibility._cut_only_data(marker))
        partial = {"omitted_paths": ["/data/key_00"], "omitted_paths_complete": False,
                   "omitted_data_only": False}
        self.assertFalse(compatibility._cut_only_data(partial))
        self.assertTrue(compatibility._cut_only_data(
            {**partial, "omitted_data_only": True}))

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
