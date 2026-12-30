"""HAMCP-641 (release 2.16.0): native dashboard save, class tests first.

These tests cover the native save path HAMCP-641 adds: capability class
``CoreCapabilityClass.DASHBOARD_CONFIGURATION_OPERATION`` with profile
``core.dashboard_configuration_operation`` and the sender
``providers.core_dashboard.CoreDashboardSaver`` (``_saver`` below is the only
place in this module that names it). The named OKs for the protected files are
D63 and D65 in ``~/handoffs/architect-outbox/release-2160-named-oks.md``.

Classes covered, each with a failing test per guard:

- ``lovelace/config/save`` is named by exactly one capability profile (the new
  one) and ``lovelace/config/delete`` by none that may send it;
- the sender sends a dict config, never a string, to a storage dashboard only,
  never to a YAML dashboard, and never ``lovelace/config/delete``;
- a save reply of ``None`` is not proof: nothing is reported verified without
  the exact read-back, and Core errors are classified, not swallowed.

Every dashboard is a disposable synthetic dict. No network, no live Home Assistant.
"""

from __future__ import annotations

import asyncio
from pathlib import Path
import re
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "hass_mcp_engineering_beta"), str(ROOT)]

PACKAGE = ROOT / "hass_mcp_engineering_beta/ha_mcp_engineering"
NEW_PROFILE = "core.dashboard_configuration_operation"
CONFIG = {"title": "Synthetic", "views": [{"title": "One", "cards": []}]}


class CoreError(Exception):
    def __init__(self, code: str, message: str = "") -> None:
        super().__init__(message or code)
        self.code = code


class FakeCore:
    def __init__(self, outcome=None) -> None:
        self.outcome = outcome
        self.sent: list[dict] = []

    async def __call__(self, payload: dict):
        self.sent.append(dict(payload))
        if isinstance(self.outcome, Exception):
            raise self.outcome
        return self.outcome


def _saver(core: FakeCore):
    from ha_mcp_engineering.providers.core_dashboard import CoreDashboardSaver  # planned API (641)

    return CoreDashboardSaver(command=core)


def _run(coro):
    return asyncio.run(coro)


class RefusalTestCase(unittest.TestCase):
    def assertRefuses(self, call) -> None:
        """The call raises a real refusal, not a missing module or a failed assert."""

        with self.assertRaises(Exception) as caught:
            _run(call())
        self.assertNotIsInstance(caught.exception, (AssertionError, ImportError))


class OnlyTheNewProfileNamesSave(unittest.TestCase):
    def test_new_capability_class_exists(self) -> None:
        from ha_mcp_engineering.ha_core_readmission.models import CoreCapabilityClass

        self.assertEqual(
            CoreCapabilityClass.DASHBOARD_CONFIGURATION_OPERATION.value, "dashboard_configuration_operation"
        )

    def test_exactly_one_profile_sends_config_save(self) -> None:
        from ha_mcp_engineering.ha_core_readmission import profiles

        text = Path(profiles.__file__).read_text(encoding="utf-8")
        # Every other profile lists save, if at all, only under never_sent;
        # exactly one declares it as the write command, and it is the new one.
        writes = re.findall(r'"write":\s*"lovelace/config/save"', text)
        self.assertEqual(len(writes), 1)
        block = text[text.index(f'"{NEW_PROFILE}"') :]
        block = block[: block.index("predispatch")]
        self.assertIn('"write": "lovelace/config/save"', block)
        for match in re.finditer(r"lovelace/config/save", text):
            head = text[max(0, match.start() - 800) : match.start()]
            line = text[text.rfind("\n", 0, match.start()) + 1 :]
            if '"write": "' in line[:40] or line.lstrip().startswith("#") or "``" in line[:80]:
                continue
            self.assertIn('"never_sent"', head)

    def test_config_delete_is_sent_by_no_profile_or_client(self) -> None:
        for path in sorted(PACKAGE.rglob("*.py")):
            text = path.read_text(encoding="utf-8")
            for match in re.finditer(r"lovelace/config/delete", text):
                line = text[: match.start()].count("\n") + 1
                window = text[max(0, match.start() - 400) : match.start()]
                self.assertRegex(
                    window,
                    r"(?i)never|forbid|refus|not[_ ]sent|NEVER_SENT",
                    f"{path.relative_to(ROOT)}:{line} names config/delete outside a never-send list",
                )

    def test_save_is_named_only_in_the_allowed_modules(self) -> None:
        # Exact string constants only: comments and docstrings may describe it.
        import ast

        allowed = {
            "ha_core_readmission/profiles.py",  # the one profile that may send it
            "governance/dashboard_metadata.py",  # never-sent list of the metadata profile
            "f3_dashboard/constants.py",  # NATIVE_SETTER_COMMAND, compared by the gateway
            "providers/core_dashboard.py",  # the one sender
            "clients/websocket.py",  # R1: the authority recheck is scoped to this command only
        }
        found = set()
        for path in PACKAGE.rglob("*.py"):
            tree = ast.parse(path.read_text(encoding="utf-8"))
            doc_nodes = {
                id(node.body[0].value)
                for node in ast.walk(tree)
                if isinstance(node, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef))
                and node.body
                and isinstance(node.body[0], ast.Expr)
                and isinstance(node.body[0].value, ast.Constant)
            }
            for node in ast.walk(tree):
                if (
                    isinstance(node, ast.Constant)
                    and node.value == "lovelace/config/save"
                    and id(node) not in doc_nodes
                ):
                    found.add(str(path.relative_to(PACKAGE)))
        self.assertLessEqual(found, allowed)
        self.assertIn("providers/core_dashboard.py", found)


class SenderShape(RefusalTestCase):
    def test_sends_one_save_with_a_dict_config_and_the_url_path(self) -> None:
        core = FakeCore(None)
        _run(_saver(core).save(url_path="synth-storage", config=CONFIG, mode="storage"))
        self.assertEqual(
            core.sent, [{"type": "lovelace/config/save", "url_path": "synth-storage", "config": CONFIG}]
        )

    def test_a_string_config_is_refused_before_any_command(self) -> None:
        core = FakeCore(None)
        self.assertRefuses(lambda: _saver(core).save(url_path="synth-storage", config="views: []", mode="storage"))
        self.assertEqual(core.sent, [])

    def test_a_yaml_dashboard_is_refused_before_any_command(self) -> None:
        core = FakeCore(None)
        self.assertRefuses(lambda: _saver(core).save(url_path="synth-yaml", config=CONFIG, mode="yaml"))
        self.assertEqual(core.sent, [])

    def test_a_malformed_url_path_is_refused_before_any_command(self) -> None:
        core = FakeCore(None)
        self.assertRefuses(lambda: _saver(core).save(url_path="../x", config=CONFIG, mode="storage"))
        self.assertEqual(core.sent, [])

    def test_the_default_dashboard_sends_no_url_path_key(self) -> None:
        core = FakeCore(None)
        _run(_saver(core).save(url_path=None, config=CONFIG, mode="storage"))
        self.assertNotIn("url_path", core.sent[0])

    def test_never_sends_config_delete(self) -> None:
        core = FakeCore(None)
        _run(_saver(core).save(url_path="synth-storage", config=CONFIG, mode="storage"))
        self.assertNotIn("lovelace/config/delete", {p["type"] for p in core.sent})


class ReplyIsNotProof(RefusalTestCase):
    def test_a_none_reply_is_unverified_until_read_back(self) -> None:
        core = FakeCore(None)
        outcome = _run(_saver(core).save(url_path="synth-storage", config=CONFIG, mode="storage"))
        self.assertIs(outcome.verified, False)
        self.assertEqual(outcome.dispatched, True)

    def test_core_errors_are_classified(self) -> None:
        for code in ("config_not_found", "error", "unauthorized", "invalid_format"):
            with self.subTest(code=code):
                core = FakeCore(CoreError(code, "synthetic"))
                with self.assertRaises(Exception) as caught:
                    _run(_saver(core).save(url_path="synth-storage", config=CONFIG, mode="storage"))
                self.assertNotIsInstance(caught.exception, (AssertionError, ImportError))
                self.assertEqual(getattr(caught.exception, "code", None), code)

    def test_a_failed_send_is_not_retried(self) -> None:
        core = FakeCore(CoreError("error", "synthetic"))
        self.assertRefuses(lambda: _saver(core).save(url_path="synth-storage", config=CONFIG, mode="storage"))
        self.assertEqual(len(core.sent), 1)


class CatalogLabelTests(unittest.TestCase):
    """What ``list_capabilities`` shows for the plan tool (HAMCP-898)."""

    def test_the_plan_tool_names_the_provider_new_plans_store(self) -> None:
        from ha_mcp_engineering.capabilities import build_capability_catalog
        from ha_mcp_engineering.f3_dashboard import constants

        rows = {
            row["tool"]: row
            for row in build_capability_catalog()["beta_native"]
        }
        self.assertEqual(
            rows["create_dashboard_update_plan"]["provider"],
            constants.NATIVE_DASHBOARD_PROVIDER,
        )
        # The old name is only for plans stored before the native save.
        self.assertNotIn(
            constants.PRE_NATIVE_DASHBOARD_PROVIDER,
            {row.get("provider") for row in rows.values()},
        )


class PreflightIdentifierTests(unittest.TestCase):
    """The F3 executor validates preflight identifiers; a command path with a
    slash is rejected as ``preflight_failed`` before any send."""

    def test_provider_contract_and_operation_are_executor_identifiers(self) -> None:
        from ha_mcp_engineering.f3 import models as f3_models
        from ha_mcp_engineering.f3_dashboard import adapter

        for name in ("PROVIDER_CONTRACT_MODEL", "PROVIDER_OPERATION"):
            with self.subTest(name=name):
                value = getattr(adapter, name)
                self.assertEqual(f3_models.validate_identifier(value, field_name=name), value)
        self.assertNotIn("/", adapter.PROVIDER_OPERATION)


class RealGatewayPrereadTests(unittest.TestCase):
    """The production gateway builds a provider authority that validates: the
    getter hash is bare 64-hex, not the ``sha256:``-prefixed fingerprint."""

    def test_gateway_preread_validates_its_authority(self) -> None:
        from f3_dashboard_support import FakeCoreDashboards
        from ha_mcp_engineering.f3_dashboard.gateway import DashboardExecutionGateway
        from ha_mcp_engineering.f3_dashboard.provider import getter_contract_hash

        self.assertRegex(getter_contract_hash(), r"^[0-9a-f]{64}$")
        core = FakeCoreDashboards(CONFIG)
        preread = _run(DashboardExecutionGateway(core.provider, response_limit=60000).preread(url_path="operations"))
        self.assertEqual(core.read_count, 1)
        self.assertEqual(core.save_count, 0)
        self.assertRegex(preread.config_hash, r"^[0-9a-f]{16}$")


class NativeSaveAdmissionTests(unittest.IsolatedAsyncioTestCase):
    """The save profile is admitted by capability checks only, never pinned.

    A fresh signed registry plus the flagged probe evidence admits it; compiled
    exact authority alone, a missing evidence row, or a profile excluded from
    capability checks never admits it. Synthetic snapshots only.
    """

    @staticmethod
    def _decision(runtime):
        return next(
            item
            for item in runtime.health_snapshot()["authority_profiles"]
            if item["capability_id"] == NEW_PROFILE
        )

    async def test_capability_checks_admit_the_save_profile_without_a_pin(self):
        from tests import test_ha_core_2026_9_integration as core9

        runtime, _source = await core9.Core20269RuntimeTests._runtime_with_dashboard_save(
            self, core9._core_2026_9_snapshot(dashboard_save=True)
        )
        decision = self._decision(runtime)
        self.assertEqual(decision["disposition"], "admitted_compatible")
        self.assertEqual(decision["reason_code"], "verified_capability_checks")

    async def test_compiled_exact_authority_alone_never_admits_it(self):
        from tests import test_ha_core_2026_9_integration as core9

        runtime, _source = await core9.Core20269RuntimeTests._runtime(
            self, core9._core_2026_9_snapshot(dashboard_save=True)
        )
        decision = self._decision(runtime)
        self.assertEqual(decision["disposition"], "unavailable")
        self.assertEqual(decision["reason_code"], "positive_authority_missing")

    async def test_missing_probe_evidence_is_not_admitted(self):
        from tests import test_ha_core_2026_9_integration as core9

        runtime, _source = await core9.Core20269RuntimeTests._runtime_with_dashboard_save(
            self, core9._core_2026_9_snapshot()
        )
        decision = self._decision(runtime)
        self.assertEqual(decision["disposition"], "unavailable")
        self.assertEqual(decision["reason_code"], "capability_evidence_missing")

    async def test_excluding_the_profile_requires_a_signed_reference(self):
        from tests import test_ha_core_2026_9_integration as core9
        from support.core_signed_reference_required import signed_reference_patch

        with signed_reference_patch():
            runtime, _source = await core9.Core20269RuntimeTests._runtime_with_dashboard_save(
                self, core9._core_2026_9_snapshot(dashboard_save=True)
            )
        rows = [
            item
            for item in runtime.health_snapshot()["authority_profiles"]
            if item["capability_id"] == NEW_PROFILE
        ]
        self.assertFalse(
            [item for item in rows if item["disposition"].startswith("admitted_")]
        )


if __name__ == "__main__":
    unittest.main()
