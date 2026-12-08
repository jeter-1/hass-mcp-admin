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

from tests.test_hamcp591_native_registry_lists import (  # noqa: E402
    CATEGORIES, CATEGORY_1, CATEGORY_READ, GROUPS, LABEL_READ, LABELS, RegistryBase, category, group, label,
)
from ha_mcp_engineering.native_reads import contracts  # noqa: E402

# Counts that hold whatever the constants say: above the old 200 and 1,024.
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
