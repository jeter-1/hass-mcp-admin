"""HAMCP-333: the delegated ``ha_get_system_health`` keeps
``{"error": "section_unavailable"}`` and adds a closed ``error_class``.

The class is chosen from fixed texts of ha-mcp 9.2.0 (51e3aac7)
``tools/tools_system.py``; the upstream text itself never leaves. Synthetic
values only.
"""

import json
from pathlib import Path
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "hass_mcp_engineering_beta"), str(ROOT)]

from ha_mcp_engineering.providers import upstream_platform_reads as platform  # noqa: E402

CANARY = "SYNTHETIC_333_CANARY"

# (upstream error text, expected class). Each text is the 9.2.0 form with a
# synthetic tail.
CASES = (
    ("requires the system_health WebSocket, which is unavailable", "system_health_unavailable"),
    ("Z-Wave JS integration not found", "integration_not_found"),
    ("Matter integration not found", "integration_not_found"),
    (f"ZHA integration not available or error: {CANARY}", "integration_unavailable"),
    (f"Z-Wave JS integration not available or error: {CANARY}", "integration_unavailable"),
    (f"Thread/OTBR integration not available: {CANARY}", "integration_unavailable"),
    (f"Thread/OTBR integration not available or error: {CANARY}", "integration_unavailable"),
    (f"Matter integration not available or error: {CANARY}", "integration_unavailable"),
    (f"Repairs data not available: {CANARY}", "repairs_unavailable"),
    (f"TimeoutError: {CANARY}", "upstream_exception"),
    (f"ConnectionError: {CANARY}", "upstream_exception"),
    (f"RuntimeError: {CANARY}", "upstream_exception"),
    # Not in the closed list: unclassified, never derived from the text.
    (f"Themes data not available: {CANARY}", "unclassified"),
    (f"Could not fetch entity states: {CANARY}", "unclassified"),
    (f"SyntheticPrivateError: {CANARY}", "unclassified"),
    (f"{CANARY} stack trace", "unclassified"),
    ("", "unclassified"),
    # An exact text with anything added is not that text.
    ("Matter integration not found " + CANARY, "unclassified"),
    ("requires the system_health WebSocket, which is unavailable" + CANARY, "unclassified"),
    # A prefix must start the text.
    (f"{CANARY} Repairs data not available: x", "unclassified"),
    (f" TimeoutError: {CANARY}", "unclassified"),
)


class ErrorClassTests(unittest.TestCase):
    def project(self, name, text):
        p = platform._Projection()
        return p, platform._project_section(p, name, {"error": text, "border_routers": [], "count": 0})

    def test_each_upstream_text_maps_to_its_closed_class(self):
        for text, expected in CASES:
            for name in platform.SECTIONS:
                with self.subTest(text=text, section=name):
                    p, out = self.project(name, text)
                    self.assertEqual(out, {"error": "section_unavailable", "error_class": expected})
                    self.assertEqual(p.reasons, {f"section_unavailable:{name}"})

    def test_the_class_set_is_closed(self):
        self.assertEqual(platform.SECTION_ERROR_CLASSES, frozenset({
            "system_health_unavailable", "integration_not_found", "integration_unavailable",
            "upstream_exception", "repairs_unavailable", "unclassified"}))
        self.assertEqual({expected for _text, expected in CASES}, set(platform.SECTION_ERROR_CLASSES))

    def test_upstream_text_never_appears(self):
        for text, _expected in CASES:
            _p, out = self.project("zha_network", text)
            rendered = json.dumps(out)
            self.assertNotIn(CANARY, rendered)
            if text:
                self.assertNotIn(text, rendered)

    def test_a_non_string_error_still_refuses(self):
        for value in (None, 1, {"message": CANARY}, [CANARY]):
            with self.subTest(value=value), self.assertRaises(ValueError) as found:
                platform._project_section(platform._Projection(), "zha_network", {"error": value})
            self.assertNotIn(CANARY, str(found.exception))

    def test_a_long_text_is_classified_by_prefix_only(self):
        _p, out = self.project("repairs", "Repairs data not available: " + "z" * 100_000)
        self.assertEqual(out["error_class"], "repairs_unavailable")


if __name__ == "__main__":
    unittest.main()
