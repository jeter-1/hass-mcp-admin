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

sys.path.insert(0, str(ROOT / "tests"))
sys.path.insert(0, str(ROOT / "scripts"))
import exact_image_admission_91_runners as runners  # noqa: E402
import test_hamcp162_yaml_admission as adm  # noqa: E402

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
    def test_retired_reads_are_matched_and_two_remain_delegated(self):
        retired = acceptance.retired_exposed_names(POLICY, frozenset(RETIRED_DELEGATED_READS))
        # ha_get_hacs_info is not an automatic read in 9.2.0 and the YAML reader is the optional reader.
        # HAMCP-690: ha_get_operation_status is retired but held for a canary, not an automatic read.
        self.assertEqual(
            retired,
            set(RETIRED_DELEGATED_READS) - {"ha_get_hacs_info", "ha_config_get_yaml", "ha_get_operation_status"},
        )
        # HAMCP-730 (2.17): 9 retired in 2.16 (HAMCP-652) plus 14 in 2.17 (the 11 gap-row
        # reads, ha_eval_template, ha_get_overview and ha_get_integration); HAMCP-809 (2.19):
        # plus ha_get_app (A2), so 24 matched and 2 remain delegated.
        self.assertEqual(len(retired), 24)
        self.assertEqual(len(automatic()), 2)
        self.assertEqual(automatic() & set(RETIRED_DELEGATED_READS), set())

    def test_no_retired_read_has_a_wire_name_but_its_native_twin_still_serves(self):
        wire = acceptance.automatic_wire_names(automatic(), BASE)
        self.assertEqual(set(wire) & set(RETIRED_DELEGATED_READS), set())
        self.assertNotIn(f"{acceptance.ALIAS_PREFIX}ha_get_skill_guide", set(wire.values()))
        # Only these three retired names are also an Engineering-native tool's own name; they
        # stay listed as that native tool, and every other retired name must be absent.
        # HAMCP-809: ha_get_app joins in 2.19 (A2).
        self.assertEqual(
            set(RETIRED_DELEGATED_READS) & BASE,
            {"ha_get_skill_guide", "ha_config_get_yaml", "ha_get_app"},
        )

    def test_the_reader_that_is_exposed_optionally_is_none(self):
        self.assertIn(acceptance.upstream_yaml_reader.TOOL_NAME, RETIRED_DELEGATED_READS)


# The advertised-name, optional-reader and count checks are driven on the real
# 9.2.0 shapes in test_hamcp652_acceptance_real_shapes.
class AcceptanceSourceFollowsTheRetirement(unittest.TestCase):
    def test_the_native_skill_guide_check_no_longer_depends_on_an_alias(self):
        self.assertIn("for read_name in (native_skill_guide.NAME,):", SOURCE)
        self.assertIn("the retired ha_get_skill_guide is still a delegated read", SOURCE)
        self.assertIn('"alias": None,', SOURCE)
        self.assertNotIn("if wire_name == read_name or read_name != native_skill_guide.NAME", SOURCE)


class RealHealthProjectionMatchesTheLaneExpectations(adm.Harness):
    """The strict-full lane reads the PUBLIC health view, which carries counts only.

    The CI failure on 350fd157 came from expecting per-tool rows the public
    projection always empties. This feeds the lane's expectations from the real
    ``health_projection()`` of the real 82-tool 9.2.0 gateway.
    """

    async def test_the_public_projection_carries_counts_not_rows_and_they_match(self):
        # The real 82-tool 9.2.0 catalog: 77 reviewed plus the 5 optional filesystem tools.
        gateway, transport = await self.gateway("9.2.0")
        view = gateway.health_projection()
        self.assertEqual(view["upstream_advertised_tool_count"], 82)
        internal = runners.internal_only_delegated_reads()
        retired = runners.retired_delegated_reads()
        matched = runners.retired_matched_reads(retired)
        # The public view never lists the withheld tools: only counts can be compared.
        self.assertEqual(view["core_withheld_tools"], [])
        self.assertEqual(view["exposed_tools"], [])
        reads = view["reviewed_automatic_read_count"]
        # 27 policy reads - 1 internal-only (ha_search) - 24 retired = 2 exposed; 24 withheld
        # (9 retired in 2.16, HAMCP-652, 14 in 2.17, HAMCP-730: the 11 gap-row reads,
        # ha_eval_template, ha_get_overview and ha_get_integration, and ha_get_app in 2.19,
        # HAMCP-809).
        self.assertEqual((reads, len(internal), len(matched)), (27, 1, 24))
        self.assertEqual(view["exact_matched_automatic_read_count"], reads)
        self.assertEqual(view["dynamically_exposed_count"], reads - len(internal) - len(matched))
        self.assertEqual(view["dynamically_exposed_count"], 2)
        self.assertEqual(view["core_withheld_read_count"], len(matched))
        # The acceptance script derives the same exposed count from the policy.
        self.assertEqual(view["dynamically_exposed_count"], len(automatic()))
        # HAMCP-690: the retired ha_get_operation_status is held, not an automatic read, so never matched.
        self.assertEqual(
            matched | {"ha_config_get_yaml", "ha_get_hacs_info", "ha_get_operation_status"},
            set(RETIRED_DELEGATED_READS),
        )
        # The optional reader is withheld as retired, not counted as exposed or core-withheld.
        self.assertEqual(view["optional_tools"][runners.YAML_READER], runners.YAML_READER_RETIRED_STATE)
        for name in runners.YAML_SIBLINGS:
            self.assertEqual(view["optional_tools"].get(name), "prohibited_withheld")
        self.assertEqual(transport.sent, [])


if __name__ == "__main__":
    unittest.main()
