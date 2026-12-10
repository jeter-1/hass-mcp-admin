"""HAMCP-641: the doubled hashing bound stays a hashing bound.

``MAX_FINGERPRINT_INPUT_BYTES`` bounds the input of ``fingerprint`` only (the
reconciliation material carries one authority selection per profile). Published
reports stay bound by ``MAX_REPORT_BYTES``. Material over the hashing bound
must still fail closed.
"""

from __future__ import annotations

from pathlib import Path
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "hass_mcp_engineering_beta"), str(ROOT)]

from ha_mcp_engineering.ha_core_readmission import models  # noqa: E402


class FingerprintBoundTests(unittest.TestCase):
    def test_bounds_are_pinned(self) -> None:
        self.assertEqual(models.MAX_REPORT_BYTES, 32_768)
        self.assertEqual(models.MAX_FINGERPRINT_INPUT_BYTES, 65_536)

    def test_report_serialization_keeps_the_report_bound(self) -> None:
        value = {"x": "a" * (models.MAX_REPORT_BYTES + 1)}
        with self.assertRaises(models.CoreReadmissionError) as caught:
            models.canonical_json(value)
        self.assertEqual(str(caught.exception), "canonical_value_oversized")

    def test_fingerprint_admits_material_up_to_the_hashing_bound(self) -> None:
        overhead = len(models.canonical_json({"x": ""}, maximum=1 << 20))
        value = {"x": "a" * (models.MAX_FINGERPRINT_INPUT_BYTES - overhead)}
        self.assertEqual(
            len(models.canonical_json(value, maximum=models.MAX_FINGERPRINT_INPUT_BYTES)),
            models.MAX_FINGERPRINT_INPUT_BYTES,
        )
        self.assertTrue(models.fingerprint(value).startswith("sha256:"))

    def test_fingerprint_material_over_the_hashing_bound_fails_closed(self) -> None:
        overhead = len(models.canonical_json({"x": ""}, maximum=1 << 20))
        value = {"x": "a" * (models.MAX_FINGERPRINT_INPUT_BYTES - overhead + 1)}
        with self.assertRaises(models.CoreReadmissionError) as caught:
            models.fingerprint(value)
        self.assertEqual(str(caught.exception), "canonical_value_oversized")

    def test_non_finite_and_unserializable_material_still_fails_closed(self) -> None:
        for value in ({"x": float("nan")}, {"x": object()}):
            with self.subTest(value=repr(value)):
                with self.assertRaises(models.CoreReadmissionError):
                    models.fingerprint(value)


if __name__ == "__main__":
    unittest.main()
