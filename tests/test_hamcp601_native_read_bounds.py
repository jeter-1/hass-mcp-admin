"""HAMCP-601 (release 2.16.0, goal D2: removing ha-mcp loses nothing): the native
group member list and the label and category text are no longer cut where
ha-mcp's own reads are not.

ha-mcp 9.2.0 returns every member of a group and the whole of a category or
label's text. The native reads kept the first 200 members and 1,024 characters
of text. They now keep up to ``MAX_MEMBERS`` and ``MAX_REGISTRY_TEXT`` (label and
category text only), both still
bounded by the reply budget, and still disclose a cut (``member_list_truncated``
and ``truncated_text``). Synthetic values only; nothing is contacted.
"""

from __future__ import annotations

from pathlib import Path
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "hass_mcp_engineering_beta"), str(ROOT)]

import json

from tests import test_hamcp591_native_lists as scene_tests  # noqa: E402
from tests import test_hamcp591_native_zones_todo as zone_tests  # noqa: E402
from tests.test_hamcp591_native_registry_lists import (  # noqa: E402
    CATEGORIES, CATEGORY_1, CATEGORY_READ, GROUPS, LABEL_READ, LABELS, RegistryBase, category, group, label,
)
from ha_mcp_engineering.native_reads import contracts, service  # noqa: E402

# Counts that hold whatever the constants say: above the old 200 and 1,024.
BUDGET = 60_000 - 4096
OLD_MEMBER_CAP = 200
OLD_TEXT_CAP = 1024


def member_ids(count):
    return [f"light.synthetic_{index:04d}" for index in range(count)]


class GroupMembers(RegistryBase):
    async def test_a_group_over_the_old_cap_keeps_every_member(self):
        members = member_ids(OLD_MEMBER_CAP + 100)
        self.set_states([group("synthetic_big", entity_id=members)])
        reply = await self.run_list(GROUPS)
        [row] = reply["groups"]
        self.assertEqual((row["member_count"], row["entity_ids"], row["entity_ids_truncated"]),
                         (len(members), members, False))
        self.assertEqual((reply["completeness"], reply["partial_reasons"]), ("complete", []))

    async def test_a_group_at_the_cap_fits_one_reply_whole(self):
        members = member_ids(contracts.MAX_MEMBERS)
        self.set_states([group("synthetic_full", entity_id=members)])
        reply = await self.run_list(GROUPS)
        [row] = reply["groups"]
        self.assertEqual((row["member_count"], len(row["entity_ids"]), row["entity_ids_truncated"]),
                         (contracts.MAX_MEMBERS, contracts.MAX_MEMBERS, False))
        self.assertEqual(reply["omitted_ids"] if "omitted_ids" in reply else [], [])
        self.assertEqual(reply["completeness"], "complete")

    async def test_a_group_over_the_cap_is_cut_and_says_so(self):
        members = member_ids(contracts.MAX_MEMBERS + 1)
        self.set_states([group("synthetic_huge", entity_id=members)])
        reply = await self.run_list(GROUPS)
        [row] = reply["groups"]
        self.assertEqual((row["member_count"], len(row["entity_ids"]), row["entity_ids_truncated"]),
                         (contracts.MAX_MEMBERS + 1, contracts.MAX_MEMBERS, True))
        self.assertEqual(reply["partial_reasons"], ["member_list_truncated"])


class LabelAndCategoryText(RegistryBase):
    async def test_label_text_over_the_old_cap_is_returned_whole(self):
        name, description = "n" * (OLD_TEXT_CAP * 3), "d" * (OLD_TEXT_CAP * 5)
        self.values[LABEL_READ] = [label("synthetic_long", name=name, description=description)]
        reply = await self.run_list(LABELS)
        [row] = reply["labels"]
        self.assertEqual((row["name"], row["description"]), (name, description))
        self.assertEqual((reply["completeness"], reply["partial_reasons"]), ("complete", []))
        self.assertEqual(reply["redaction"]["truncated_field_count"], 0)

    async def test_category_text_over_the_old_cap_is_returned_whole(self):
        name = "c" * (OLD_TEXT_CAP * 4)
        self.values[f"{CATEGORY_READ}#automation"] = [category(CATEGORY_1, name=name)]
        reply = await self.run_list(CATEGORIES, scope="automation")
        [row] = reply["categories"]
        self.assertEqual(row["name"], name)
        self.assertEqual((reply["completeness"], reply["partial_reasons"]), ("complete", []))

    async def test_a_label_with_every_text_field_at_the_cap_fits_one_reply(self):
        text = "t" * contracts.MAX_REGISTRY_TEXT
        self.values[LABEL_READ] = [label("synthetic_cap", name=text, description=text, color=text, icon=text)]
        reply = await self.run_list(LABELS)
        [row] = reply["labels"]
        self.assertEqual((row["name"], row["description"], row["color"], row["icon"]), (text,) * 4)
        self.assertEqual((reply["completeness"], reply["partial_reasons"]), ("complete", []))

    async def test_text_over_the_cap_is_cut_and_counted(self):
        self.values[LABEL_READ] = [label("synthetic_over", description="d" * (contracts.MAX_REGISTRY_TEXT + 10))]
        reply = await self.run_list(LABELS)
        [row] = reply["labels"]
        self.assertLess(len(row["description"]), contracts.MAX_REGISTRY_TEXT + 64)
        self.assertEqual(reply["redaction"]["truncated_field_count"], 1)
        self.assertEqual(reply["partial_reasons"], ["truncated_text"])

    async def test_pages_of_long_text_lose_no_row(self):
        text = "t" * contracts.MAX_REGISTRY_TEXT
        self.values[LABEL_READ] = [label(f"synthetic_{index:02d}", name=text, description=text)
                                   for index in range(12)]
        seen, cursor = [], None
        for _ in range(12):
            arguments = {"cursor": cursor} if cursor else {}
            reply = await self.run_list(LABELS, **arguments)
            seen += [row["label_id"] for row in reply["labels"]]
            self.assertEqual(reply.get("omitted_ids", []), [])
            cursor = reply.get("next_cursor")
            if not cursor:
                break
        self.assertEqual(seen, [f"synthetic_{index:02d}" for index in range(12)])


def long_ids(count, length):
    """``count`` distinct entity ids, each ``length`` characters long."""

    prefix = "light."
    return [(prefix + f"{index:04d}").ljust(length, "x") for index in range(count)]


def compact_size(reply):
    return len(json.dumps(reply, separators=(",", ":")))


class OversizedGroupRows(RegistryBase):
    """A row that cannot fit a page alone is cut to a disclosed prefix, not dropped."""

    async def one_group(self, members):
        self.set_states([group("synthetic_big", entity_id=members)])
        reply = await self.run_list(GROUPS)
        self.assertEqual(reply.get("omitted_ids", []), [])
        [row] = reply["groups"]
        return reply, row

    async def assert_cut(self, count, length):
        members = long_ids(count, length)
        reply, row = await self.one_group(members)
        self.assertEqual(row["member_count"], count)
        self.assertTrue(row["entity_ids_truncated"])
        self.assertTrue(0 < len(row["entity_ids"]) < count)
        self.assertEqual(row["entity_ids"], members[:len(row["entity_ids"])])
        self.assertEqual((reply["completeness"], reply["partial_reasons"]), ("partial", ["member_list_truncated"]))
        self.assertLessEqual(compact_size(reply), 60_000)

    async def test_1000_short_ids_are_cut_to_a_prefix_and_say_so(self):
        await self.assert_cut(1000, 53)

    async def test_1000_longest_ids_are_cut_to_a_prefix_and_say_so(self):
        await self.assert_cut(1000, 255)

    async def test_200_longest_ids_fit_whole(self):
        members = long_ids(200, 255)
        reply, row = await self.one_group(members)
        self.assertEqual((row["entity_ids"], row["entity_ids_truncated"]), (members, False))
        self.assertEqual((reply["completeness"], reply["partial_reasons"]), ("complete", []))

    async def test_the_cut_leaves_the_page_nearly_full(self):
        members = long_ids(1000, 255)
        reply, _ = await self.one_group(members)
        # The cut keeps the longest prefix the page can hold, not a token one:
        # what is left over is the reserved head, cursor room and one id.
        self.assertGreater(compact_size(reply), BUDGET - 2000)

    async def test_a_cut_row_does_not_hide_its_neighbours(self):
        self.set_states([group("synthetic_a", entity_id=["light.synthetic_one"]),
                         group("synthetic_big", entity_id=long_ids(1000, 255)),
                         group("synthetic_z", entity_id=["light.synthetic_two"])])
        seen, cursor = [], None
        for _ in range(6):
            reply = await self.run_list(GROUPS, **({"cursor": cursor} if cursor else {}))
            self.assertEqual(reply.get("omitted_ids", []), [])
            seen += [row["entity_id"] for row in reply["groups"]]
            cursor = reply.get("next_cursor")
            if not cursor:
                break
        self.assertEqual(seen, ["group.synthetic_a", "group.synthetic_big", "group.synthetic_z"])


class OversizedSceneRows(scene_tests.Base):
    async def test_a_scene_with_1000_longest_ids_is_cut_not_dropped(self):
        self.set_states([self.scene("synthetic_big", entity_id=long_ids(1000, 255))])
        reply = await self.report()
        self.assertEqual(reply.get("omitted_ids", []), [])
        [row] = reply["scenes"]
        self.assertEqual((row["member_count"], row["entity_ids_truncated"]), (1000, True))
        self.assertTrue(0 < len(row["entity_ids"]) < 1000)
        self.assertEqual(reply["partial_reasons"], ["member_list_truncated"])

    async def test_a_scene_with_1000_short_ids_is_cut_not_dropped(self):
        self.set_states([self.scene("synthetic_big", entity_id=long_ids(1000, 53))])
        reply = await self.report()
        self.assertEqual(reply.get("omitted_ids", []), [])
        [row] = reply["scenes"]
        self.assertTrue(row["entity_ids_truncated"])


class OversizedZoneRows(zone_tests.ZoneBase):
    async def test_a_zone_with_two_full_lists_keeps_its_location_and_cuts_both_lists(self):
        persons = [f"person.{index:04d}".ljust(26, "x") for index in range(1000)]
        trackers = [f"device_tracker.{index:04d}".ljust(26, "x") for index in range(1000)]
        self.values[zone_tests.STATES] = [zone_tests.zone("synthetic_big", persons=persons, device_trackers=trackers)]
        reply = await self.run_list()
        self.assertEqual(reply.get("omitted_ids", []), [])
        [row] = reply["zones"]
        self.assertEqual((row["latitude"], row["longitude"]), (zone_tests.LATITUDE_NEEDLE, zone_tests.LONGITUDE_NEEDLE))
        self.assertEqual((row["person_count"], row["device_tracker_count"]), (1000, 1000))
        self.assertTrue(row["person_ids_truncated"] and row["device_tracker_ids_truncated"])
        self.assertEqual(reply["partial_reasons"], ["member_list_truncated"])
        self.assertLessEqual(compact_size(reply), 60_000)


class OversizedTextRows(RegistryBase):
    async def test_a_label_with_an_8192_emoji_description_is_cut_not_dropped(self):
        self.values[LABEL_READ] = [label("synthetic_emoji", description="\U0001F600" * contracts.MAX_REGISTRY_TEXT)]
        reply = await self.run_list(LABELS)
        self.assertEqual(reply.get("omitted_ids", []), [])
        [row] = reply["labels"]
        self.assertTrue(0 < len(row["description"]) < contracts.MAX_REGISTRY_TEXT)
        self.assertTrue(row["description"].endswith("...<truncated>"))
        self.assertEqual((reply["partial_reasons"], reply["redaction"]["truncated_field_count"]),
                         (["truncated_text"], 1))
        self.assertLessEqual(compact_size(reply), 60_000)

    async def test_two_8192_cjk_fields_are_both_cut_to_one_common_length(self):
        text = "\u6f22" * contracts.MAX_REGISTRY_TEXT
        self.values[LABEL_READ] = [label("synthetic_cjk", name=text, description=text)]
        reply = await self.run_list(LABELS)
        self.assertEqual(reply.get("omitted_ids", []), [])
        [row] = reply["labels"]
        self.assertTrue(row["name"].endswith("...<truncated>") and row["description"].endswith("...<truncated>"))
        self.assertEqual(len(row["name"]), len(row["description"]))
        self.assertEqual(reply["redaction"]["truncated_field_count"], 2)
        self.assertLessEqual(compact_size(reply), 60_000)

    async def test_a_cut_row_keeps_its_identity_and_a_secret_past_the_old_cap_never_returns(self):
        secret = scene_tests.SECRET
        description = "\u6f22" * 9000 + secret
        self.values[LABEL_READ] = [label("synthetic_secret", name="n" * 4000, description=description)]
        reply = await self.run_list(LABELS)
        [row] = reply["labels"]
        self.assertEqual(row["label_id"], "synthetic_secret")
        self.assertNotIn(secret, json.dumps(reply))

    async def test_a_row_that_fits_is_left_exactly_as_it_was(self):
        text = "t" * 20_000
        self.values[LABEL_READ] = [label("synthetic_fits", name=text[:8192], description=text[:8192])]
        reply = await self.run_list(LABELS)
        [row] = reply["labels"]
        self.assertEqual((len(row["name"]), len(row["description"])), (8192, 8192))
        self.assertEqual(reply["partial_reasons"], [])


class RowInsideTheEmptyHead(RegistryBase):
    """HAMCP601-R3 (Cursor r2): a row sized against an empty page head was
    dropped when its own redaction lengthened the real head. The fit is judged
    against the head the pager subtracts, so the row is cut, never dropped,
    and the redaction it carries is counted."""

    async def assert_kept_with_redaction(self, reply, identity_key, identity):
        self.assertEqual(reply.get("omitted_ids", []), [])
        [row] = reply[identity_key]
        self.assertEqual(row[{"groups": "entity_id", "labels": "label_id"}[identity_key]], identity)
        self.assertGreaterEqual(reply["redaction"]["redacted_field_count"], 1)
        self.assertIn("redacted_by_policy", reply["partial_reasons"])
        self.assertNotIn(scene_tests.SECRET, json.dumps(reply))
        self.assertLessEqual(compact_size(reply), 60_000)
        return row

    async def test_a_group_inside_the_empty_head_whose_name_is_redacted_is_cut_not_dropped(self):
        name = f"Kitchen {scene_tests.SECRET}"
        self.set_states([group("synthetic_big", entity_id=long_ids(1000, 52), friendly_name=name)])
        reply = await self.run_list(GROUPS)
        row = await self.assert_kept_with_redaction(reply, "groups", "group.synthetic_big")
        self.assertEqual(row["member_count"], 1000)
        self.assertTrue(row["entity_ids_truncated"] and 0 < len(row["entity_ids"]) < 1000)
        self.assertIn("member_list_truncated", reply["partial_reasons"])

    async def test_a_label_inside_the_empty_head_whose_name_is_redacted_is_cut_not_dropped(self):
        emoji = "\U0001F600"
        self.values[LABEL_READ] = [label("synthetic_emoji", name=f"Kitchen {scene_tests.SECRET}",
                                         description=emoji * 4609)]
        reply = await self.run_list(LABELS)
        row = await self.assert_kept_with_redaction(reply, "labels", "synthetic_emoji")
        self.assertTrue(0 < len(row["description"]) < 4609 + 20)
        self.assertGreaterEqual(reply["redaction"]["truncated_field_count"], 1)

    async def test_no_group_size_around_the_page_edge_is_dropped(self):
        name = f"Kitchen {scene_tests.SECRET}"
        for length in range(49, 56):
            with self.subTest(length=length):
                self.set_states([group("synthetic_big", entity_id=long_ids(1000, length), friendly_name=name)])
                reply = await self.run_list(GROUPS)
                self.assertEqual(reply.get("omitted_ids", []), [])
                [row] = reply["groups"]
                self.assertGreaterEqual(reply["redaction"]["redacted_field_count"], 1)
                self.assertNotIn(scene_tests.SECRET, json.dumps(reply))
                self.assertLessEqual(compact_size(reply), 60_000)
                self.assertGreater(len(row["entity_ids"]), 900)

    async def test_no_label_size_around_the_page_edge_is_dropped(self):
        for count in range(4560, 4640, 7):
            with self.subTest(count=count):
                self.values[LABEL_READ] = [label("synthetic_emoji", name=f"Kitchen {scene_tests.SECRET}",
                                                 description="\U0001F600" * count)]
                reply = await self.run_list(LABELS)
                self.assertEqual(reply.get("omitted_ids", []), [])
                self.assertGreaterEqual(reply["redaction"]["redacted_field_count"], 1)
                self.assertNotIn(scene_tests.SECRET, json.dumps(reply))
                self.assertLessEqual(compact_size(reply), 60_000)

    async def test_a_row_that_fits_the_real_head_is_not_cut_for_a_head_it_does_not_have(self):
        self.set_states([group("synthetic_big", entity_id=long_ids(1000, 51))])
        reply = await self.run_list(GROUPS)
        [row] = reply["groups"]
        self.assertEqual((len(row["entity_ids"]), row["entity_ids_truncated"]), (1000, False))
        self.assertEqual((reply["completeness"], reply["partial_reasons"]), ("complete", []))

    async def test_a_row_that_fits_beside_a_redacted_neighbour_is_kept_and_counted(self):
        self.set_states([group("synthetic_a", entity_id=["light.synthetic_one"], friendly_name=f"Kitchen {scene_tests.SECRET}"),
                         group("synthetic_b", entity_id=long_ids(1000, 51))])
        reply = await self.run_list(GROUPS)
        self.assertEqual(reply.get("omitted_ids", []), [])
        self.assertEqual(reply["redaction"]["redacted_field_count"], 1)
        self.assertNotIn(scene_tests.SECRET, json.dumps(reply))
        self.assertLessEqual(compact_size(reply), 60_000)


class HeadGrowthFromANeighbourCut(RegistryBase):
    """A row that must be cut adds a truncation to the page head, which can push
    a neighbouring row that fitted the head without it past the page edge. The
    cut set is found to a fixed point, so that neighbour is cut, not dropped."""

    def edge_ids(self, longer):
        # 1000 ids of 51 characters, the first ``longer`` of them one character
        # longer: the row's size moves one character at a time across the edge.
        return [(f"light.{index:04d}").ljust(52 if index < longer else 51, "x") for index in range(1000)]

    async def test_a_neighbour_beside_a_cut_row_at_the_page_edge_is_never_dropped(self):
        cut_row = group("synthetic_zz_big", entity_id=long_ids(1000, 255))
        cut_at = []
        for longer in range(0, 1001, 20):
            with self.subTest(longer=longer):
                self.set_states([group("synthetic_aa_edge", entity_id=self.edge_ids(longer)), cut_row])
                reply = await self.run_list(GROUPS)
                self.assertEqual(reply.get("omitted_ids", []), [])
                [row] = reply["groups"]
                self.assertEqual(row["entity_id"], "group.synthetic_aa_edge")
                self.assertLessEqual(compact_size(reply), 60_000)
                if row["entity_ids_truncated"]:
                    cut_at.append(longer)
        # The sweep reaches the band where the head's growth alone forces the cut.
        self.assertTrue(cut_at, "no size in the sweep needed the neighbour's cut")
        self.assertLess(cut_at[0], 1000)


class SecretPastTheOldScanWindow(RegistryBase):
    """HAMCP601-R4 (Cursor r2): text now runs to 8,192 characters, so a known
    secret can sit well past character 1,024 and must still be removed."""

    async def test_a_secret_at_2000_is_removed_and_the_text_after_it_kept(self):
        secret = scene_tests.SECRET
        description = "Synthetic note. " * 125 + secret + " PAST_SECRET_MARKER " + "tail text. " * 20
        self.assertTrue(1024 < description.index(secret) < contracts.MAX_REGISTRY_TEXT)
        self.values[LABEL_READ] = [label("synthetic_deep", description=description)]
        reply = await self.run_list(LABELS)
        [row] = reply["labels"]
        self.assertNotIn(secret, json.dumps(reply))
        self.assertIn("PAST_SECRET_MARKER", row["description"])
        self.assertIn("redacted_by_policy", reply["partial_reasons"])
        self.assertEqual(reply["redaction"]["redacted_field_count"], 1)


class PersonTrackers(unittest.TestCase):
    def test_the_projection_names_a_cut_tracker_list(self):
        from ha_mcp_engineering.native_reads import projections
        trackers = [f"device_tracker.synthetic_{index}" for index in range(contracts.MAX_MEMBERS + 1)]
        fields, invalid, own = projections.project_person({"name": "Synthetic", "source": "storage",
                                                           "has_user": False, "has_picture": False,
                                                           "device_trackers": trackers})
        self.assertEqual((len(fields["device_trackers"]), fields["device_trackers_truncated"], invalid, own),
                         (contracts.MAX_MEMBERS, True, [], {"member_list_truncated"}))
        fields, _invalid, own = projections.project_person({"name": "Synthetic", "source": "storage",
                                                            "has_user": False, "has_picture": False,
                                                            "device_trackers": trackers[:3]})
        self.assertEqual((fields["device_trackers_truncated"], own), (False, set()))


class FitRow(unittest.TestCase):
    def test_a_cut_never_touches_the_identity_or_a_flag(self):
        row = {"label_id": "i" * 100, "name": "n" * 100, "description": "d" * 100, "invalid_fields": ["x"]}
        tally, reasons = service._Tally(), set()
        fitted = service._fit_row(contracts.LABELS, row, lambda r: False,
                                  lambda r: len(r["name"]) <= 24, tally, reasons)
        self.assertEqual((fitted["label_id"], fitted["invalid_fields"]), ("i" * 100, ["x"]))
        self.assertTrue(fitted["name"].endswith("...<truncated>"))
        self.assertEqual(tally.truncated, 2)

    def test_a_row_nothing_can_fit_is_returned_unchanged(self):
        row = {"label_id": "x", "name": "n" * 100}
        fitted = service._fit_row(contracts.LABELS, row, lambda r: False, lambda r: False,
                                  service._Tally(), set())
        self.assertEqual(fitted, row)


class Constants(unittest.TestCase):
    def test_the_caps_are_above_the_ones_ha_mcp_does_not_have(self):
        self.assertGreater(contracts.MAX_MEMBERS, OLD_MEMBER_CAP)
        self.assertGreater(contracts.MAX_REGISTRY_TEXT, OLD_TEXT_CAP)
        self.assertEqual((contracts.MAX_MEMBERS, contracts.MAX_REGISTRY_TEXT), (1000, 8192))

    def test_only_the_label_and_category_lists_take_the_larger_text_cap(self):
        wide = {name for name, value in vars(contracts).items()
                if isinstance(value, contracts.ListContract) and value.max_text != contracts.MAX_TEXT}
        self.assertEqual(wide, {"LABELS", "CATEGORIES"})
        self.assertEqual(contracts.MAX_TEXT, OLD_TEXT_CAP)


if __name__ == "__main__":
    unittest.main()
