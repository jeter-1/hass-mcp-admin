"""HAMCP-549 IR-2120-001: TOOL_AUDIT.md 2.12.0 catalog totals match the code."""

from __future__ import annotations

import json
from pathlib import Path
import re
import subprocess
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
BETA = ROOT / "hass_mcp_engineering_beta"
sys.path.insert(0, str(BETA))

from ha_mcp_engineering.tools.registry import ENGINEERING_STATIC_TOOL_COUNT  # noqa: E402

RELEASE = "2.12.0"
# The 2.12.0 totals (static, connector total, delegated). The 2.12.0 sections
# are history: a later release adds tools without rewriting them (HAMCP-591).
RELEASE_TOTALS = (91, 117, 26)
TOTALS = re.compile(
    r"The\s+2\.12\.0\s+catalog\s+is\s+(\d+)\s+Engineering\s+tools,\s+(\d+)\s+"
    r"with\s+the\s+(\d+)\s+upstream\s+tools\."
)
ANY_COUNT = re.compile(r"\b(\d+)\s+(?:Engineering\s+|upstream\s+)?tools\b")


def release_sections(text: str, release: str) -> list[tuple[str, str]]:
    sections = re.split(r"(?m)^(?=## )", text)
    return [
        (section.splitlines()[0], section)
        for section in sections
        if section.startswith("## ") and f"({release} build" in section.splitlines()[0]
    ]


def context_counts() -> dict:
    result = subprocess.run(
        [
            sys.executable,
            str(ROOT / "scripts" / "codex-context.py"),
            "--repo-root",
            str(ROOT),
            "--format",
            "json",
        ],
        cwd=ROOT,
        text=True,
        capture_output=True,
        check=False,
        timeout=15,
    )
    if result.returncode != 0:
        raise AssertionError(result.stderr)
    return json.loads(result.stdout)["tool_counts"]


def count_errors(text: str, static: int, total: int, delegated: int) -> list[str]:
    """Return every disagreement between the 2.12.0 sections and the code."""
    errors = []
    sections = release_sections(text, RELEASE)
    if not sections:
        errors.append(f"no ({RELEASE} build ...) section in TOOL_AUDIT.md")
    for heading, body in sections:
        flat = " ".join(body.split())
        found = TOTALS.findall(flat)
        if not found:
            errors.append(f"{heading}: no '{RELEASE} catalog is ...' sentence")
        for stated in found:
            if tuple(int(value) for value in stated) != (static, total, delegated):
                errors.append(
                    f"{heading}: states {stated[0]}/{stated[1]}/{stated[2]}, "
                    f"code has {static}/{total}/{delegated}"
                )
        for number in ANY_COUNT.findall(flat):
            if int(number) not in {static, total, delegated}:
                errors.append(f"{heading}: stale count '{number} tools'")
    return errors


class ToolAuditCatalogCountTests(unittest.TestCase):
    def setUp(self):
        self.counts = context_counts()
        self.static = ENGINEERING_STATIC_TOOL_COUNT
        self.total = self.counts["expected_connector_total"]
        # HAMCP-652: no read is delegated to ha-mcp any more.
        self.delegated = 0
        self.text = (ROOT / "TOOL_AUDIT.md").read_text(encoding="utf-8")

    def test_registration_counts_are_consistent(self):
        self.assertEqual(self.counts["static_registered"], self.static)
        self.assertEqual(self.static, self.total)

    def test_release_sections_state_the_release_totals(self):
        self.assertGreaterEqual(len(release_sections(self.text, RELEASE)), 2)
        self.assertEqual(count_errors(self.text, *RELEASE_TOTALS), [])

    def test_the_release_totals_are_consistent_and_not_above_the_code(self):
        static, total, delegated = RELEASE_TOTALS
        self.assertEqual(static + delegated, total)
        self.assertLessEqual(static, self.static)

    def test_pin_refuses_a_stale_or_missing_sentence(self):
        sentence = (
            f"The {RELEASE} catalog is {self.static} Engineering tools, "
            f"{self.total} with the {self.delegated} upstream tools."
        )
        heading = f"## Example ({RELEASE} build, synthetic)\n\n"
        for stale in (
            heading + sentence.replace(f"{self.static} Engineering", f"{self.static - 2} Engineering"),
            heading + sentence.replace(f"{self.total} with", f"{self.total - 1} with"),
            heading + sentence.replace(f"the {self.delegated} upstream", f"the {self.delegated + 1} upstream"),
            heading + sentence + " The catalog stays at 89 tools.",
            heading + "There is no new tool.",
        ):
            with self.subTest(text=stale):
                self.assertNotEqual(
                    count_errors(stale, self.static, self.total, self.delegated), []
                )
        self.assertNotEqual(count_errors("## Other (2.4.2-beta.15)\n", self.static, self.total, self.delegated), [])
        self.assertEqual(count_errors(heading + sentence, self.static, self.total, self.delegated), [])


if __name__ == "__main__":
    unittest.main()
