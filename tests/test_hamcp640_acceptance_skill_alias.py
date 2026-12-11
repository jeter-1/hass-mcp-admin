"""HAMCP-640: the exact-image read-gateway acceptance expects the upstream
skill guide under its ``ha_mcp__`` alias, and proves the plain name is served
natively from the pinned shipped library."""

from __future__ import annotations

import copy
import hashlib
import importlib.util
from pathlib import Path
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "hass_mcp_engineering_beta"), str(ROOT)]

SPEC = importlib.util.spec_from_file_location(
    "hamcp640_acceptance_skill_alias_module",
    ROOT / "scripts" / "exact_image_read_gateway_acceptance.py",
)
acceptance = importlib.util.module_from_spec(SPEC)
assert SPEC.loader is not None
SPEC.loader.exec_module(acceptance)

LIBRARY = acceptance.shipped_skill_library()
SKILL = acceptance.SKILL_NAME
FILE = acceptance.SKILL_ENTRY


def native_reply() -> dict:
    entry = LIBRARY.skill(SKILL).file(FILE)
    return {
        "success": True,
        "data": {
            "success": True,
            "skill": SKILL,
            "file": FILE,
            "bytes": entry.size,
            "sha256": entry.sha256,
            "content": entry.text,
        },
        "metadata": {
            "provider": "engineering",
            "fallback": "none",
            "fallback_occurred": False,
            "upstream_calls": 0,
        },
    }


def problem(reply: dict) -> str | None:
    return acceptance.native_skill_guide_problem(
        reply, skill=SKILL, file=FILE, library=LIBRARY
    )


class AutomaticWireNameTests(unittest.TestCase):
    def test_a_read_a_native_tool_owns_is_expected_under_the_alias(self):
        self.assertEqual(
            acceptance.automatic_wire_names(
                {"ha_get_skill_guide", "ha_get_state"},
                {"ha_get_skill_guide", "get_server_health"},
            ),
            {
                "ha_get_skill_guide": "ha_mcp__ha_get_skill_guide",
                "ha_get_state": "ha_get_state",
            },
        )

    def test_with_no_native_twin_every_read_keeps_its_name(self):
        self.assertEqual(
            acceptance.automatic_wire_names({"ha_get_state"}, {"get_server_health"}),
            {"ha_get_state": "ha_get_state"},
        )

    def test_the_current_native_set_owns_the_skill_guide_name(self):
        base = {tool.name for tool in acceptance.registered_tools(
            acceptance.get_registered_server()).values()}
        self.assertIn("ha_get_skill_guide", base)
        wire = acceptance.automatic_wire_names({"ha_get_skill_guide"}, base)
        self.assertEqual(wire["ha_get_skill_guide"], "ha_mcp__ha_get_skill_guide")


class NativeServingTests(unittest.TestCase):
    def test_a_native_reply_with_the_pinned_bytes_passes(self):
        self.assertIsNone(problem(native_reply()))

    def test_a_gateway_reply_is_refused(self):
        reply = native_reply()
        reply["metadata"]["provider"] = "upstream_read_gateway"
        self.assertEqual(problem(reply), "native skill guide provider is not engineering")

    def test_a_reported_upstream_call_is_refused(self):
        reply = native_reply()
        reply["metadata"]["upstream_calls"] = 1
        self.assertEqual(problem(reply), "native skill guide reported an upstream call")

    def test_a_fallback_is_refused(self):
        reply = native_reply()
        reply["metadata"]["fallback_occurred"] = True
        self.assertEqual(problem(reply), "native skill guide reported a fallback")

    def test_a_failure_is_refused(self):
        reply = native_reply()
        reply["success"] = False
        self.assertEqual(problem(reply), "native skill guide did not succeed")

    def test_changed_bytes_are_refused(self):
        reply = native_reply()
        reply["data"]["content"] += " "
        self.assertEqual(problem(reply), "served bytes differ from the pinned manifest digest")

    def test_a_matching_digest_over_other_bytes_is_still_refused(self):
        reply = native_reply()
        changed = reply["data"]["content"] + "x"
        reply["data"]["content"] = changed
        reply["data"]["sha256"] = hashlib.sha256(changed.encode()).hexdigest()
        self.assertEqual(problem(reply), "served bytes differ from the pinned manifest digest")

    def test_a_wrong_reported_digest_is_refused(self):
        reply = native_reply()
        reply["data"]["sha256"] = "0" * 64
        self.assertEqual(problem(reply), "served digest differs from the pinned manifest")

    def test_missing_or_duplicated_content_is_refused(self):
        reply = native_reply()
        del reply["data"]["content"]
        self.assertEqual(problem(reply), "native skill guide returned no single content value")
        reply = native_reply()
        reply["data"]["extra"] = copy.deepcopy(reply["data"])
        self.assertEqual(problem(reply), "native skill guide returned no single content value")

    def test_a_file_the_manifest_does_not_list_is_refused(self):
        self.assertEqual(
            acceptance.native_skill_guide_problem(
                native_reply(), skill=SKILL, file="nope.md", library=LIBRARY
            ),
            "pinned manifest does not list the skill file",
        )


if __name__ == "__main__":
    unittest.main()
