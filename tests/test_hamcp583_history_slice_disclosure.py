"""HAMCP-583: every surface that describes get_history_slices states the
HAMCP-565 slice-0 reads. Offline; reads source text and the shipped tables.

The window-start read ([start, start + 1 us)) and the at-most-one slice-0
re-read are real Core requests inside the 12-read cap. A description that
drops them understates what the tool reads.
"""

from __future__ import annotations

import ast
import json
from pathlib import Path
import re
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "hass_mcp_engineering_beta")]

from ha_mcp_engineering.capabilities import CAPABILITY_PROVIDER_MATRIX  # noqa: E402
from ha_mcp_engineering.providers.routing import ANALYTICAL_PROVIDER_POLICIES  # noqa: E402

TOOL_SOURCE = ROOT / "hass_mcp_engineering_beta" / "ha_mcp_engineering" / "tools" / "history_slices.py"


def flat(text: str) -> str:
    return re.sub(r"\s+", " ", text)


def docstring() -> str:
    tree = ast.parse(TOOL_SOURCE.read_text(encoding="utf-8"))
    functions = [node for node in tree.body
                 if isinstance(node, ast.AsyncFunctionDef) and node.name == "get_history_slices"]
    assert len(functions) == 1, functions
    return flat(ast.get_docstring(functions[0]) or "")


def security_paragraph() -> str:
    text = (ROOT / "docs" / "SECURITY.md").read_text(encoding="utf-8")
    bullets = [bullet for bullet in re.split(r"\n(?=- )", text) if bullet.startswith("- **`get_history_slices`**")]
    assert len(bullets) == 1, len(bullets)
    return flat(bullets[0])


def matrix_detail() -> str:
    matrix = json.loads((ROOT / "docs" / "read_coverage_matrix.json").read_text(encoding="utf-8"))
    rows = [row for source in matrix["sources"] for row in source.get("read_paths", ())
            if row.get("tool") == "get_history_slices"]
    assert len(rows) == 1, len(rows)
    return rows[0]["detail"]


def generated_matrix_row() -> str:
    lines = [line for line in (ROOT / "docs" / "READ_COVERAGE_MATRIX.md").read_text(encoding="utf-8").splitlines()
             if line.startswith("| `get_history_slices` |")]
    assert len(lines) == 1, len(lines)
    return lines[0]


def route_scope() -> str:
    return ANALYTICAL_PROVIDER_POLICIES["get_history_slices"]["scope"]


def security_justification() -> str:
    rows = [row for row in CAPABILITY_PROVIDER_MATRIX
            if row.get("tool") == "get_history_slices" and row.get("capability") == "history_slices"]
    assert len(rows) == 1, len(rows)
    return rows[0]["security_justification"]


class SliceZeroReadDisclosureTests(unittest.TestCase):
    # Each surface must name the window-start read, say it happens until
    # slice 0 is checked, and bound the slice-0 re-read to one.
    SURFACES = {
        "tool description": (docstring, (
            "until slice 0 has been checked, each page also reads the state Core reports at the window start",
            "reads slice 0 once more when the two disagree",
        )),
        "SECURITY.md": (security_paragraph, (
            "Until slice 0 has been checked, each page also reads `[start, start + 1 µs)` in the same form "
            "for the state at the window start",
            "reads slice 0 once more; a second disagreement fails closed with no start state (HAMCP-565)",
        )),
        "read-coverage matrix": (matrix_detail, (
            "on each page until slice 0 is checked the 12 include one read of the window-start state "
            "and at most one slice-0 re-read (HAMCP-565)",
        )),
        "generated read-coverage matrix": (generated_matrix_row, (
            "on each page until slice 0 is checked the 12 include one read of the window-start state "
            "and at most one slice-0 re-read (HAMCP-565)",
        )),
        "route scope": (route_scope, (
            "plus, on each page until slice 0 is checked, one read of the state at the window start "
            "([start, start + 1 us)) and at most one re-read of slice 0 when the two disagree",
        )),
        "security_justification": (security_justification, (
            "plus, on each page until slice 0 is checked, one same-form read of the state at the window start "
            "and at most one re-read of slice 0 when the two disagree",
        )),
    }

    def test_every_surface_states_the_slice_zero_reads(self):
        for name, (read, phrases) in self.SURFACES.items():
            text = read()
            for phrase in phrases:
                with self.subTest(surface=name, phrase=phrase):
                    self.assertIn(phrase, text)

    def test_no_surface_still_claims_one_read_per_slice(self):
        stale = ("one sanitized Home Assistant Core history read per slice",
                 "One fixed Core GET /api/history/period per slice window",
                 "one fixed GET /api/history/period per slice window",
                 "native Core request per slice",
                 "Core REST request per slice")
        security = flat((ROOT / "docs" / "SECURITY.md").read_text(encoding="utf-8"))
        for name, text in (("tool description", docstring()), ("SECURITY.md", security),
                           ("route scope", route_scope()), ("security_justification", security_justification())):
            for phrase in stale:
                with self.subTest(surface=name, phrase=phrase):
                    self.assertNotIn(phrase, text)


if __name__ == "__main__":
    unittest.main()
