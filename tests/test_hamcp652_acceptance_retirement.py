"""HAMCP-652: the exact-image acceptance and its lane runners follow the retired reads.

The strict-full exact-image lane and the real Home Assistant lane are CI-only.
These tests pin, on the reviewed 9.2.0 policy and on the script source, what
those lanes now expect: the 11 retired delegated reads are absent (never listed
or aliased, never dispatched), their native twins still serve, and the
remaining reads keep their reviewed accounting.
"""

from __future__ import annotations

import importlib.util
from pathlib import Path
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "hass_mcp_engineering_beta"), str(ROOT)]

SPEC = importlib.util.spec_from_file_location(
    "hamcp652_acceptance_retirement_module",
    ROOT / "scripts" / "exact_image_read_gateway_acceptance.py",
)
acceptance = importlib.util.module_from_spec(SPEC)
assert SPEC.loader is not None
SPEC.loader.exec_module(acceptance)

from ha_mcp_engineering.ha_core_readmission.routes import (  # noqa: E402
    INTERNAL_ONLY_DELEGATED_READS,
    RETIRED_DELEGATED_READS,
)
from ha_mcp_engineering.tools import ENGINEERING_STATIC_TOOL_NAMES  # noqa: E402
from ha_mcp_engineering.upstream_tool_policy import (  # noqa: E402
    load_reviewed_upstream_release_registry,
)

SOURCE = (ROOT / "scripts" / "exact_image_read_gateway_acceptance.py").read_text(encoding="utf-8")
POLICY = load_reviewed_upstream_release_registry().by_version["9.2.0"].policy
BASE = frozenset(ENGINEERING_STATIC_TOOL_NAMES)


def automatic() -> set[str]:
    reads = {entry.exposed_name for entry in POLICY.tools if entry.is_read_route}
    reads -= acceptance.retired_exposed_names(POLICY, frozenset(RETIRED_DELEGATED_READS))
    reads -= acceptance.internal_only_exposed_names(POLICY, frozenset(INTERNAL_ONLY_DELEGATED_READS))
    return reads


class RetiredReadsOnTheReviewedPolicy(unittest.TestCase):
    def test_nine_retired_reads_are_matched_and_seventeen_remain_delegated(self):
        retired = acceptance.retired_exposed_names(POLICY, frozenset(RETIRED_DELEGATED_READS))
        # ha_get_hacs_info is not an automatic read in 9.2.0 and the YAML reader is the optional reader.
        self.assertEqual(retired, set(RETIRED_DELEGATED_READS) - {"ha_get_hacs_info", "ha_config_get_yaml"})
        self.assertEqual(len(retired), 9)
        self.assertEqual(len(automatic()), 17)
        self.assertEqual(automatic() & set(RETIRED_DELEGATED_READS), set())

    def test_no_retired_read_has_a_wire_name_but_its_native_twin_still_serves(self):
        wire = acceptance.automatic_wire_names(automatic(), BASE)
        self.assertEqual(set(wire) & set(RETIRED_DELEGATED_READS), set())
        self.assertNotIn(f"{acceptance.ALIAS_PREFIX}ha_get_skill_guide", set(wire.values()))
        # Only these two retired names are also an Engineering-native tool's own name; they
        # stay listed as that native tool, and every other retired name must be absent.
        self.assertEqual(set(RETIRED_DELEGATED_READS) & BASE, {"ha_get_skill_guide", "ha_config_get_yaml"})

    def test_the_reader_that_is_exposed_optionally_is_none(self):
        self.assertIn(acceptance.upstream_yaml_reader.TOOL_NAME, RETIRED_DELEGATED_READS)


class AcceptanceSourceFollowsTheRetirement(unittest.TestCase):
    def test_the_advertised_check_exempts_native_twins_and_refuses_the_aliases(self):
        self.assertIn("not (retired - base_names) & names", SOURCE)
        self.assertNotIn("require(not retired & names", SOURCE)
        self.assertIn('f"{ALIAS_PREFIX}{name}" for name in retired}', SOURCE)
        self.assertIn("a retired delegated read is advertised under its alias", SOURCE)

    def test_the_optional_reader_is_not_exposed_when_retired(self):
        self.assertIn("and name not in RETIRED_DELEGATED_READS", SOURCE)

    def test_the_native_skill_guide_check_no_longer_depends_on_an_alias(self):
        self.assertIn("for read_name in (native_skill_guide.NAME,):", SOURCE)
        self.assertIn("the retired ha_get_skill_guide is still a delegated read", SOURCE)
        self.assertIn('"alias": None,', SOURCE)
        self.assertNotIn("if wire_name == read_name or read_name != native_skill_guide.NAME", SOURCE)

    def test_the_counts_follow_the_retired_set(self):
        self.assertIn("== len(automatic | optional_wire)", SOURCE)
        self.assertIn('gateway_state.get("core_withheld_read_count") == len(retired)', SOURCE)


if __name__ == "__main__":
    unittest.main()
