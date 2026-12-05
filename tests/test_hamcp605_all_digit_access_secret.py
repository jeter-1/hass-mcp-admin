"""HAMCP-605: startup refuses an all-digit access secret.

An all-digit secret of the minimum length has a small search space and is
the shape a mistyped or pasted numeric identifier takes. ``validate_settings``
refuses it with one fixed message that names no secret value. Secrets are
unmistakably synthetic and are never printed.
"""

from __future__ import annotations

import dataclasses
import json
from pathlib import Path
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "hass_mcp_engineering_beta"), str(ROOT / "tests"), str(ROOT)]

from ha_mcp_engineering.application import validate_settings  # noqa: E402
from ha_mcp_engineering.configuration import MIN_ACCESS_SECRET_LENGTH, Settings  # noqa: E402
from ha_mcp_engineering.errors import ConfigurationError  # noqa: E402

DIGIT_MESSAGE = "access_secret must not consist only of digits"


def settings_with(secret: str) -> Settings:
    return Settings(
        ha_url="http://supervisor/core", ha_token="synthetic-hamcp605-token",
        access_secret=secret, port=8100,
        audit_path="unused-synthetic-audit.jsonl", rate_limit_per_minute=120, rate_limit_burst=20,
        destructive_services=frozenset(),
    )


def issues_for(secret: str) -> list[str]:
    try:
        validate_settings(settings_with(secret))
    except ConfigurationError as exc:
        return list(exc.details["issues"])
    return []


class AllDigitAccessSecretTests(unittest.TestCase):
    def test_all_digit_secrets_of_every_accepted_length_are_refused(self):
        for length in (MIN_ACCESS_SECRET_LENGTH, MIN_ACCESS_SECRET_LENGTH + 1, 64):
            secret = "7" * length
            with self.subTest(length=length):
                self.assertIn(DIGIT_MESSAGE, issues_for(secret))

    def test_unicode_digits_are_refused_too(self):
        secret = "٣" * MIN_ACCESS_SECRET_LENGTH  # ARABIC-INDIC DIGIT THREE
        self.assertIn(DIGIT_MESSAGE, issues_for(secret))

    def test_the_refusal_names_no_secret_value(self):
        secret = "4815162342" * 3
        with self.assertRaises(ConfigurationError) as raised:
            validate_settings(settings_with(secret))
        rendered = json.dumps([str(raised.exception), raised.exception.details], default=str)
        self.assertIn(DIGIT_MESSAGE, rendered)
        self.assertNotIn(secret, rendered)
        self.assertNotIn(secret[:8], rendered)

    def test_mixed_secrets_of_the_minimum_length_are_accepted(self):
        for secret in (
            "synthetic-hamcp605-access-secret",
            "a" + "1" * (MIN_ACCESS_SECRET_LENGTH - 1),
            "1" * (MIN_ACCESS_SECRET_LENGTH - 1) + "z",
            "1234567890-1234567890-12",
        ):
            with self.subTest(shape=len(secret)):
                self.assertEqual(issues_for(secret), [])

    def test_the_length_floor_still_applies_and_does_not_double_report(self):
        short_digits = "9" * (MIN_ACCESS_SECRET_LENGTH - 1)
        issues = issues_for(short_digits)
        self.assertIn(
            f"access_secret is unset or shorter than {MIN_ACCESS_SECRET_LENGTH} characters", issues
        )
        self.assertNotIn(DIGIT_MESSAGE, issues)
        self.assertIn(
            f"access_secret is unset or shorter than {MIN_ACCESS_SECRET_LENGTH} characters",
            issues_for(""),
        )

    def test_other_settings_are_unaffected(self):
        settings = dataclasses.replace(settings_with("synthetic-hamcp605-access-secret"), port=0)
        with self.assertRaises(ConfigurationError) as raised:
            validate_settings(settings)
        issues = raised.exception.details["issues"]
        self.assertIn("port must be between 1 and 65535", issues)
        self.assertNotIn(DIGIT_MESSAGE, issues)
        self.assertFalse([item for item in issues if item.startswith("access_secret")])


if __name__ == "__main__":
    unittest.main()
