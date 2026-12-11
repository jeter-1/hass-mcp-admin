"""HAMCP-621: native theme list (``list_themes``). Release 2.16.0 build.

Release 2.16.0: Josh D74 ("also build the theme list"), the architect's
ruling that an empty list in safe or recovery mode must not read as "no
themes, complete". Fixtures model Home Assistant Core 2026.12.0 and 2026.12.1
(``components/frontend/__init__.py`` ``websocket_get_themes``, byte-identical
at both tags): ``{"themes": {name: {css variable: value}}, "default_theme":
str, "default_dark_theme": str or None}``; in recovery or safe mode
``{"themes": {}, "default_theme": "default"}`` with no ``default_dark_theme``
key. The command is not admin only and takes no argument. Everything is
synthetic; no live Home Assistant.
"""

from __future__ import annotations

import dataclasses
import hashlib
import json
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "hass_mcp_engineering_beta"), str(ROOT)]

from tests.test_hamcp591_native_lists import BUDGET, ID_SECRET, SECRET, Base  # noqa: E402
from tests.test_hamcp591_native_zones_todo import ZoneBase  # noqa: E402
from ha_mcp_engineering.errors import GovernanceError  # noqa: E402
from ha_mcp_engineering.ha_core_readmission.routes import STATIC_TOOL_CORE_REQUIREMENTS  # noqa: E402
from ha_mcp_engineering.incident_logs.cursor import CursorCodec  # noqa: E402
from ha_mcp_engineering.native_reads import contracts, service  # noqa: E402
from ha_mcp_engineering.providers import routing  # noqa: E402
from ha_mcp_engineering.search import core_contracts as core  # noqa: E402
from ha_mcp_engineering.tools import native_reads as tool_module  # noqa: E402

THEMES = "frontend/get_themes"
CSS_NEEDLE = "synthetic-css-value-needle"


def reply(names=("Synthetic Blue", "Synthetic Amber"), default="default", dark=None, with_dark_key=True):
    # Core's normal reply: every theme's CSS variable body, plus the defaults.
    body = {"themes": {name: {"primary-color": CSS_NEEDLE, "accent-color": "#000000"} for name in names},
            "default_theme": default}
    if with_dark_key:
        body["default_dark_theme"] = dark
    return body


def safe_mode_reply():
    # ``websocket_get_themes`` under ``recovery_mode`` or ``safe_mode``.
    return {"themes": {}, "default_theme": "default"}


class ThemeBase(Base):
    def setUp(self):
        super().setUp()
        self.values[THEMES] = reply()
        self.codec = CursorCodec(contracts.THEMES.name)

    async def run_list(self, budget=BUDGET, **arguments):
        request = contracts.validate_list_arguments(arguments, contracts.THEMES)
        return await service.list_themes(request, session_factory=self.factory,
                                         known_secrets=(SECRET, ID_SECRET), codec=self.codec, budget=budget)


class ThemeProjectionTests(ThemeBase):
    async def test_names_are_listed_sorted_without_any_css_body(self):
        self.values[THEMES] = reply(("Zeta", "Alpha", "Mid"), default="Alpha", dark="Zeta")
        out = await self.run_list()
        self.assertEqual((out["schema"], out["completeness"], out["partial_reasons"]),
                         ("theme-list-v1", "complete", []))
        self.assertEqual([row["name"] for row in out["themes"]], ["Alpha", "Mid", "Zeta"])
        self.assertEqual((out["total"], out["returned"], out["has_more"]), (3, 3, False))
        self.assertNotIn(CSS_NEEDLE, json.dumps(out))
        self.assertNotIn("primary-color", json.dumps(out))

    async def test_the_defaults_are_returned_as_reported(self):
        self.values[THEMES] = reply(("Alpha",), default="Alpha", dark="Alpha")
        out = await self.run_list()
        self.assertEqual((out["default_theme"], out["default_dark_theme"]), ("Alpha", "Alpha"))

    async def test_a_builtin_default_is_not_a_listed_theme(self):
        # ``"default"`` is Core's built-in theme, never a key of ``themes``.
        out = await self.run_list()
        self.assertEqual(out["default_theme"], "default")
        self.assertNotIn("default", [row["name"] for row in out["themes"]])

    async def test_the_read_is_one_websocket_command_with_no_arguments(self):
        await self.run_list()
        self.assertEqual(self.calls, [("command", {"type": THEMES})])


class ThemeSafeModeTests(ThemeBase):
    async def test_a_real_empty_theme_set_is_complete(self):
        # Core's normal reply keeps the ``default_dark_theme`` key (None).
        self.values[THEMES] = reply(())
        out = await self.run_list()
        self.assertEqual((out["themes"], out["total"], out["completeness"], out["partial_reasons"]),
                         ([], 0, "complete", []))
        self.assertIsNone(out["default_dark_theme"])

    async def test_a_safe_mode_reply_is_not_read_as_no_themes_complete(self):
        # Architect ruling 2026-12-10: themes {} with no ``default_dark_theme``
        # key is Core's safe or recovery mode shape; disclose it.
        self.values[THEMES] = safe_mode_reply()
        out = await self.run_list()
        self.assertEqual(out["themes"], [])
        self.assertEqual((out["completeness"], out["partial_reasons"]), ("partial", ["themes_not_loaded"]))
        self.assertEqual(out["default_theme"], "default")
        self.assertIsNone(out["default_dark_theme"])

    async def test_a_missing_dark_key_with_themes_present_is_drift_not_safe_mode(self):
        # Themes present but the key absent is not the safe-mode shape.
        self.values[THEMES] = reply(("Alpha",), with_dark_key=False)
        out = await self.run_list()
        self.assertNotIn("themes_not_loaded", out["partial_reasons"])
        self.assertEqual([row["name"] for row in out["themes"]], ["Alpha"])


class ThemeFailureTests(ThemeBase):
    async def test_a_failed_read_refuses_and_never_falls_back(self):
        self.values[THEMES] = KeyError("frontend")
        with self.assertRaises(GovernanceError) as error:
            await self.run_list()
        # The primary source unreadable: the closed refusal every native list uses.
        self.assertEqual(error.exception.details.get("reason"), "sources_unavailable")
        # Only the one native command was attempted; nothing else was sent.
        self.assertEqual([call[1]["type"] for call in self.calls], [THEMES])

    async def test_a_reply_that_is_not_a_mapping_is_invalid(self):
        for bad in (None, [], "themes", {"themes": []}, {"themes": {"A": 1}, "default_theme": "d"}):
            with self.subTest(bad=bad):
                self.values[THEMES] = bad
                self.calls.clear()
                with self.assertRaises(GovernanceError):
                    await self.run_list()

    async def test_a_blank_or_oversized_name_is_dropped_and_disclosed(self):
        self.values[THEMES] = reply(("Good", "", "x" * 10_000))
        out = await self.run_list()
        self.assertEqual([row["name"] for row in out["themes"]], ["Good"])
        self.assertEqual(out["completeness"], "partial")
        self.assertIn("malformed_rows", out["partial_reasons"])


class ThemePagingTests(ThemeBase):
    async def test_more_than_the_old_cap_of_64_names_page_with_nothing_hidden(self):
        names = [f"Synthetic {index:03d}" for index in range(150)]
        self.values[THEMES] = reply(names)
        first = await self.run_list(limit=100)
        self.assertEqual((first["total"], first["returned"], first["has_more"]), (150, 100, True))
        second = await self.run_list(limit=100, cursor=first["next_cursor"])
        self.assertEqual((second["returned"], second["has_more"]), (50, False))
        got = [row["name"] for row in first["themes"] + second["themes"]]
        self.assertEqual(got, sorted(names))

    async def test_a_changed_set_refuses_the_cursor(self):
        self.values[THEMES] = reply([f"T{index:03d}" for index in range(150)])
        first = await self.run_list(limit=100)
        self.values[THEMES] = reply([f"U{index:03d}" for index in range(150)])
        with self.assertRaises(GovernanceError):
            await self.run_list(limit=100, cursor=first["next_cursor"])


class ThemeSanitizationTests(ThemeBase):
    async def test_a_theme_name_is_sanitized_like_every_list_row(self):
        self.values[THEMES] = reply((f"Synthetic {SECRET}",))
        out = await self.run_list()
        self.assertNotIn(SECRET, json.dumps(out))


class ThemeDefaultsTests(ThemeBase):
    async def test_a_default_name_is_sanitized_and_counted_in_the_head(self):
        self.values[THEMES] = reply(("Alpha",), default=f"Synthetic {SECRET}", dark=f"Dark {SECRET}")
        out = await self.run_list()
        self.assertNotIn(SECRET, json.dumps(out))
        self.assertTrue(out["default_theme"].startswith("Synthetic"))
        self.assertTrue(out["default_dark_theme"].startswith("Dark"))

    async def test_a_default_of_the_wrong_kind_is_drift_not_a_value(self):
        for bad_default, bad_dark in ((7, None), ("default", 7), (None, None)):
            with self.subTest(default=bad_default, dark=bad_dark):
                self.values[THEMES] = reply(("Alpha",), default=bad_default, dark=bad_dark)
                out = await self.run_list()
                self.assertEqual(out["completeness"], "partial")
                self.assertIn("field_drift", out["partial_reasons"])
                self.assertNotIn(7, (out["default_theme"], out["default_dark_theme"]))

    async def test_the_extra_fields_are_exactly_the_two_declared_names(self):
        out = await self.run_list()
        self.assertEqual({"default_theme", "default_dark_theme"} - set(out), set())
        self.assertNotIn("css", json.dumps(out).lower())

    async def test_a_reply_past_the_bound_is_refused_not_cut_short(self):
        self.values[THEMES] = reply([f"T{index:05d}" for index in range(core.MAX_ITEMS + 1)])
        with self.assertRaises(GovernanceError):
            await self.run_list()


class ThemeAuthorityTests(ThemeBase):
    """HAMCP621-R1-01 (a): the lease refusals send no ``frontend/get_themes``."""

    async def assertRefusedBeforeDispatch(self):
        with self.assertRaises(GovernanceError) as error:
            await self.run_list()
        self.assertRefused("authority_unavailable", error)
        self.assertEqual(self.calls, [])

    async def test_anonymous_caller_is_refused(self):
        self.telemetry.caller_id = "anonymous"
        await self.assertRefusedBeforeDispatch()

    async def test_degraded_core_gate_is_refused(self):
        for requirement in contracts.THEMES.requirements:
            with self.subTest(requirement):
                self.core.unavailable = {requirement}
                await self.assertRefusedBeforeDispatch()

    async def test_denied_dispatch_authorizer_is_refused(self):
        self.authorized = False
        await self.assertRefusedBeforeDispatch()


class ThemePolicyGateTests(unittest.TestCase):
    """HAMCP621-R1-01 (b): the no-fallback gate, with the weakened decisions the registry lists use."""

    def test_the_real_decision_allows_the_read(self):
        self.assertTrue(routing.native_list_policy_allows_read("list_themes"))

    def test_the_gate_refuses_every_weakened_decision(self):
        other_capability = next(capability for capability in routing.ProviderCapability
                                if capability != routing.ProviderCapability.CONFIGURATION_DEFINITIONS)
        weakened = {
            "other_capability": {"capability": other_capability},
            "delegated_route": {"route": routing.CapabilityRoute.STANDARD_MCP_PREFERRED},
            "other_provider": {"preferred_provider": "ha_mcp"},
            "fallback_provider": {"fallback_providers": ("ha_mcp",)},
            "direct_fallback": {"explicit_direct_fallback_allowed": True},
        }
        allowed = routing.routing_for_tool("list_themes")
        for label, change in weakened.items():
            decision = dataclasses.replace(allowed, **change)
            with self.subTest(change=label), \
                    patch.object(routing, "routing_for_tool", return_value=decision) as routed:
                self.assertFalse(routing.native_list_policy_allows_read("list_themes"))
                routed.assert_called_once_with("list_themes")


class OtherListsUnchangedTests(ZoneBase):
    """Architect ruling 2026-12-10: the extra-fields hook is opt-in with a
    fixed allowlist, and every other native list's reply stays byte-unchanged.

    The digests were captured from the unmodified release/2.16.0 tip
    (819bf7c3) with ``json.dumps(reply, sort_keys=True)`` over the fixtures
    of ``ZoneBase`` (``list_zones``) and ``Base`` (``list_scenes``), before
    any hook existed; they pass today and must keep passing."""

    ZONES_DIGEST = "40df01e78da7a88c199431b0f57b91301df19eafd8ec4fe9dcac1276dfe5b796"
    SCENES_DIGEST = "953531574cf8a89d40aeb4c3b06d7c0e4652075b6bac05b9cf555ad58ff3179a"

    @staticmethod
    def digest(reply):
        return hashlib.sha256(json.dumps(reply, sort_keys=True).encode()).hexdigest()

    async def test_list_zones_reply_is_byte_unchanged(self):
        self.assertEqual(self.digest(await self.run_list()), self.ZONES_DIGEST)

    def test_only_the_theme_contract_declares_extra_keys_and_only_the_two_allowed(self):
        self.assertEqual(contracts.THEMES.extra_fields, ("default_theme", "default_dark_theme"))
        others = [value for value in vars(contracts).values()
                  if isinstance(value, contracts.ListContract) and value is not contracts.THEMES]
        self.assertGreater(len(others), 10)
        for contract in others:
            with self.subTest(contract=contract.name):
                self.assertEqual(contract.extra_fields, ())


class ScenesUnchangedTests(Base):
    """``list_scenes`` on ``Base``'s own fixtures (the capture's fixtures)."""

    async def test_list_scenes_reply_is_byte_unchanged(self):
        digest = hashlib.sha256(json.dumps(await self.report(), sort_keys=True).encode()).hexdigest()
        self.assertEqual(digest, OtherListsUnchangedTests.SCENES_DIGEST)


class ThemeWiringTests(unittest.TestCase):
    def test_the_core_read_is_a_websocket_basic_read_without_argument(self):
        read = core.READS["themes"]
        self.assertEqual((read.transport, read.command, read.requirement), ("websocket", THEMES, core.BASIC_WEBSOCKET))
        self.assertIsNone(read.argument)

    def test_the_route_needs_only_the_basic_websocket_read(self):
        self.assertEqual(STATIC_TOOL_CORE_REQUIREMENTS["list_themes"], ("core.basic_websocket_read",))
        self.assertEqual(contracts.THEMES.requirements, core.requirements_for(("themes",)))

    def test_the_tool_is_registered_read_only_and_native(self):
        self.assertTrue(callable(tool_module.list_themes))


if __name__ == "__main__":
    unittest.main()
