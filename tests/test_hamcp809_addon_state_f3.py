"""HAMCP-809 (A2 c): F3 preparation, locks and preflight for add-on start/stop.

Start and stop of another add-on run only on the Supervisor add-on client.
The prepared authority binds that client's evidence for the one action; the
exact add-on is held exclusively under the same ``addon:{slug}`` key a
restart uses; preflight refuses a plan whose add-on state moved.
"""

from __future__ import annotations

from dataclasses import replace
import json
from pathlib import Path
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "hass_mcp_engineering_beta"))

from ha_mcp_engineering.f3.operational_models import (  # noqa: E402
    RESTART_ADDON,
    START_ADDON,
    STOP_ADDON,
    canonical_json,
    recompute_operational_prepared_hash,
    stable_hash,
    validate_prepared_operational_authority,
)
from ha_mcp_engineering.providers import supervisor_addons  # noqa: E402

from tests.f3_operational_fixtures import (  # noqa: E402
    PROVIDER_SLUG,
    make_context,
    prepare_context,
)


ACTIONS = {START_ADDON: "start", STOP_ADDON: "stop"}
OTHER = {START_ADDON: "stop", STOP_ADDON: "start"}


def rehash(prepared):
    return replace(
        prepared,
        prepared_operation_hash=recompute_operational_prepared_hash(prepared),
    )


class AddonStatePreparationTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self.temporary = tempfile.TemporaryDirectory()
        self.root = Path(self.temporary.name)

    def tearDown(self) -> None:
        self.temporary.cleanup()

    async def prepared(self, operation, **kwargs):
        context = make_context(self.root / operation, operation, **kwargs)
        return context, await prepare_context(context)

    async def test_provider_arguments_are_the_slug_and_one_action(self):
        for operation, action in ACTIONS.items():
            with self.subTest(operation=operation):
                _context, prepared = await self.prepared(operation)
                self.assertEqual(
                    json.loads(prepared.provider_arguments_json),
                    {"slug": "local_example", "action": action},
                )
                self.assertEqual(
                    prepared.provider_operation,
                    f"supervisor_rest_addon_{action}",
                )

    async def test_authority_holds_only_its_own_action_evidence(self):
        # The other action's evidence, another provider slug, or another
        # evidence hash is refused even with every hash recomputed.
        for operation in ACTIONS:
            _context, prepared = await self.prepared(operation)
            validate_prepared_operational_authority(prepared)
            other = canonical_json(
                supervisor_addons.provider_evidence(OTHER[operation])
            )
            cases = {
                "other_action_evidence": replace(
                    prepared,
                    provider_evidence_json=other,
                    provider_identity_evidence_hash=stable_hash(
                        json.loads(other)
                    ),
                ),
                "provider_slug": replace(
                    prepared, authoritative_provider_slug=PROVIDER_SLUG
                ),
                "evidence_hash": replace(
                    prepared, provider_identity_evidence_hash="f" * 64
                ),
            }
            for name, tampered in cases.items():
                with self.subTest(operation=operation, case=name):
                    with self.assertRaisesRegex(
                        ValueError, "prepared direct provider evidence is invalid"
                    ):
                        validate_prepared_operational_authority(
                            rehash(tampered)
                        )


class AddonStateLockTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self.temporary = tempfile.TemporaryDirectory()
        self.root = Path(self.temporary.name)

    def tearDown(self) -> None:
        self.temporary.cleanup()

    async def test_the_exact_addon_is_held_exclusively_under_the_restart_key(self):
        context = make_context(self.root / "restart", RESTART_ADDON)
        restart = await prepare_context(context)
        restart_key = next(
            item.key
            for item in context.adapter.lock_requests(restart)
            if item.mode.value == "exclusive"
        )
        for operation, action in ACTIONS.items():
            with self.subTest(operation=operation):
                context = make_context(self.root / operation, operation)
                prepared = await prepare_context(context)
                requests = {
                    item.key: item
                    for item in context.adapter.lock_requests(prepared)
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
                self.assertEqual(
                    tuple(scope.value for scope in held.scopes), ("resource",)
                )
                self.assertEqual(
                    held.reason_codes, (f"installed_addon_{action}",)
                )
                self.assertEqual(held.key, restart_key)
                self.assertEqual(
                    prepared.selective_hold_keys, ("addon:local_example",)
                )


class AddonStatePreflightTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self.temporary = tempfile.TemporaryDirectory()
        self.root = Path(self.temporary.name)

    def tearDown(self) -> None:
        self.temporary.cleanup()

    async def preflight(self, operation, change=None):
        context = make_context(self.root / operation, operation)
        prepared = await prepare_context(context)
        if change is not None:
            prepared = change(context.lifecycle.baseline, prepared) or prepared
        strategy = context.adapter.strategies[operation]
        result = await strategy.preflight_evidence(prepared)
        return context, result

    async def test_the_unchanged_addon_and_state_are_eligible(self):
        for operation in ACTIONS:
            with self.subTest(operation=operation):
                _context, (eligible, code, fields, _fresh) = (
                    await self.preflight(operation)
                )
                self.assertEqual((eligible, code, fields), (True, "eligible", ()))

    async def test_a_moved_state_is_stale_before_any_send(self):
        def moved(baseline, _prepared):
            baseline["addon"]["state"] = "error"

        def expected(baseline, _prepared):
            baseline["expected_state"] = "error"

        def unplanned(_baseline, prepared):
            planned = prepared.baseline
            planned.pop("expected_state")
            return replace(prepared, baseline_json=canonical_json(planned))

        for operation in ACTIONS:
            for name, change in (
                ("state_moved", moved),
                ("expected_state_changed", expected),
                ("planned_expected_state_missing", unplanned),
            ):
                with self.subTest(operation=operation, case=name):
                    context, (eligible, code, fields, _fresh) = (
                        await self.preflight(operation, change)
                    )
                    self.assertEqual(
                        (eligible, code, fields),
                        (False, "stale_baseline", ("addon_state",)),
                    )
                    self.assertEqual(context.lifecycle.provider_dispatches, 0)

    async def test_a_changed_addon_is_stale(self):
        def renamed(baseline, _prepared):
            baseline["addon"]["version"] = "9.9.9"

        def reclassified(baseline, _prepared):
            baseline["target_class"] = "engineering_addon"

        for operation in ACTIONS:
            for name, change in (("version", renamed), ("class", reclassified)):
                with self.subTest(operation=operation, case=name):
                    _context, (eligible, code, fields, _fresh) = (
                        await self.preflight(operation, change)
                    )
                    self.assertEqual(
                        (eligible, code, fields),
                        (False, "stale_baseline", ("addon_identity",)),
                    )

    async def test_only_the_supervisor_provider_is_eligible(self):
        def other_provider(_baseline, prepared):
            return replace(prepared, provider_id="upstream_operational_lifecycle")

        for operation in ACTIONS:
            with self.subTest(operation=operation):
                _context, (eligible, code, fields, _fresh) = (
                    await self.preflight(operation, other_provider)
                )
                self.assertEqual(
                    (eligible, code, fields),
                    (False, "exact_contract_mismatch", ("provider_contract",)),
                )


if __name__ == "__main__":
    unittest.main()
