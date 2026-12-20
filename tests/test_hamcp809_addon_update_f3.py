"""HAMCP-809 (A2 d): F3 authority, locks and preflight for add-on update.

An update of another add-on runs only on the Supervisor add-on client's
``update`` evidence. The add-on is held exclusively under the same
``addon:{slug}`` key a restart, start or stop uses, both in the adapter's
lock requests and in the legacy conflict map; preflight refuses a plan
whose installed or latest version moved.
"""

from __future__ import annotations

from dataclasses import replace
import json
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "hass_mcp_engineering_beta"))

from ha_mcp_engineering.f3.operational_locks import LockMode  # noqa: E402
from ha_mcp_engineering.f3.operational_models import (  # noqa: E402
    RESTART_ADDON,
    UPDATE_ADDON,
    canonical_json,
    recompute_operational_prepared_hash,
    stable_hash,
    validate_prepared_operational_authority,
)
from ha_mcp_engineering.f3_runtime.runtime import F3RuntimeIntegration  # noqa: E402
from ha_mcp_engineering.governance.models import ChangeOperation  # noqa: E402
from ha_mcp_engineering.providers import supervisor_addons  # noqa: E402

from tests.f3_operational_fixtures import (  # noqa: E402
    PROVIDER_SLUG,
    make_context,
    prepare_context,
)


def rehash(prepared):
    return replace(
        prepared,
        prepared_operation_hash=recompute_operational_prepared_hash(prepared),
    )


class _Root(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self.temporary = tempfile.TemporaryDirectory()
        self.root = Path(self.temporary.name)

    def tearDown(self) -> None:
        self.temporary.cleanup()


class AddonUpdateAuthorityTests(_Root):
    async def test_authority_holds_only_the_update_evidence(self):
        context = make_context(self.root / "update", UPDATE_ADDON)
        prepared = await prepare_context(context)
        validate_prepared_operational_authority(prepared)
        self.assertEqual(
            json.loads(prepared.provider_arguments_json),
            {"slug": "local_example", "action": "update"},
        )
        restart = canonical_json(supervisor_addons.provider_evidence("restart"))
        cases = {
            "restart_evidence": replace(
                prepared,
                provider_evidence_json=restart,
                provider_identity_evidence_hash=stable_hash(json.loads(restart)),
            ),
            "provider_slug": replace(
                prepared, authoritative_provider_slug=PROVIDER_SLUG
            ),
            "evidence_hash": replace(
                prepared, provider_identity_evidence_hash="f" * 64
            ),
        }
        for name, tampered in cases.items():
            with self.subTest(case=name):
                with self.assertRaisesRegex(
                    ValueError, "prepared direct provider evidence is invalid"
                ):
                    validate_prepared_operational_authority(rehash(tampered))


class AddonUpdateLockTests(_Root):
    async def test_the_addon_is_held_exclusively_under_the_restart_key(self):
        context = make_context(self.root / "restart", RESTART_ADDON)
        restart = await prepare_context(context)
        restart_key = next(
            item.key
            for item in context.adapter.lock_requests(restart)
            if item.mode.value == "exclusive"
        )
        context = make_context(self.root / "update", UPDATE_ADDON)
        prepared = await prepare_context(context)
        requests = {
            item.key: item for item in context.adapter.lock_requests(prepared)
        }
        self.assertEqual(
            {key: item.mode.value for key, item in requests.items()},
            {
                "addon:home-assistant-supervisor": "shared",
                "addon:local_example": "exclusive",
                "home_assistant:core": "shared",
            },
        )
        held = requests["addon:local_example"]
        self.assertEqual(tuple(scope.value for scope in held.scopes), ("resource",))
        self.assertEqual(held.reason_codes, ("installed_addon_update",))
        self.assertEqual(held.key, restart_key)
        self.assertEqual(prepared.selective_hold_keys, ("addon:local_example",))

    def test_the_legacy_conflict_map_holds_the_addon_exclusively(self):
        # A pre-F3 task conflicts with an update on the same exclusive key.
        stub = SimpleNamespace(_merge_lock_mode=F3RuntimeIntegration._merge_lock_mode)
        plan = SimpleNamespace(
            contract_version=3,
            operation=ChangeOperation.UPDATE_ADDON,
            target_id="local_example",
        )
        modes = F3RuntimeIntegration._legacy_plan_lock_modes(stub, plan, ())
        self.assertEqual(modes["addon:local_example"], LockMode.EXCLUSIVE)
        self.assertEqual(modes["home_assistant:core"], LockMode.SHARED)


class AddonUpdatePreflightTests(_Root):
    async def preflight(self, change=None):
        context = make_context(self.root / "update", UPDATE_ADDON)
        prepared = await prepare_context(context)
        if change is not None:
            prepared = change(context.lifecycle.baseline, prepared) or prepared
        strategy = context.adapter.strategies[UPDATE_ADDON]
        result = await strategy.preflight_evidence(prepared)
        return context, result

    async def test_the_unchanged_versions_are_eligible(self):
        _context, (eligible, code, fields, _fresh) = await self.preflight()
        self.assertEqual((eligible, code, fields), (True, "eligible", ()))

    async def test_a_moved_version_is_stale_before_any_send(self):
        def latest(baseline, _prepared):
            baseline["latest_version"] = "1.4.0"

        def relation(baseline, _prepared):
            baseline["version_relation"] = "not_comparable"

        def unplanned(_baseline, prepared):
            planned = prepared.baseline
            planned.pop("latest_version")
            return replace(prepared, baseline_json=canonical_json(planned))

        for name, change in (
            ("latest_moved", latest),
            ("relation_moved", relation),
            ("planned_latest_missing", unplanned),
        ):
            with self.subTest(case=name):
                context, (eligible, code, fields, _fresh) = await self.preflight(
                    change
                )
                self.assertEqual(
                    (eligible, code, fields),
                    (False, "stale_baseline", ("addon_versions",)),
                )
                self.assertEqual(context.lifecycle.provider_dispatches, 0)


if __name__ == "__main__":
    unittest.main()
