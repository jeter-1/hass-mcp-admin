"""HAMCP-809 (A2 h): F3 authority, locks, preflight and outcomes for options.

An options write to another add-on runs only on the Supervisor add-on
client's ``set_addon_options`` evidence. The add-on is held exclusively under the
same ``addon:{slug}`` key a restart, start, stop or update uses, both in the
adapter's lock requests and in the legacy conflict map. Preflight refuses a
plan whose bound options state or process moved. Dispatch reports
Supervisor's answer as ok, definitive or ambiguous; only a verified ok write
leaves a rollback descriptor, and only in this process.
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
    SET_ADDON_OPTIONS,
    canonical_json,
    recompute_operational_prepared_hash,
    stable_hash,
    validate_prepared_operational_authority,
)
from ha_mcp_engineering.f3.operational_strategies import (  # noqa: E402
    MAX_OPTIONS_PROCESS_ENTRIES,
    AddonOptionsOperationStrategy,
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


async def no_hook():
    return None


class _Root(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self.temporary = tempfile.TemporaryDirectory()
        self.root = Path(self.temporary.name)

    def tearDown(self) -> None:
        self.temporary.cleanup()

    async def prepared(self, name="options"):
        context = make_context(self.root / name, SET_ADDON_OPTIONS)
        return context, await prepare_context(context)


class AddonOptionsAuthorityTests(_Root):
    async def test_authority_holds_only_the_set_addon_options_evidence(self):
        _context, prepared = await self.prepared()
        validate_prepared_operational_authority(prepared)
        self.assertEqual(
            json.loads(prepared.provider_arguments_json),
            {"slug": "local_example", "action": "set_addon_options"},
        )
        cases = {}
        for action in ("restart", "update"):
            evidence = canonical_json(supervisor_addons.provider_evidence(action))
            cases[f"{action}_evidence"] = replace(
                prepared,
                provider_evidence_json=evidence,
                provider_identity_evidence_hash=stable_hash(json.loads(evidence)),
            )
        cases["provider_slug"] = replace(
            prepared, authoritative_provider_slug=PROVIDER_SLUG
        )
        cases["evidence_hash"] = replace(
            prepared, provider_identity_evidence_hash="f" * 64
        )
        for name, tampered in cases.items():
            with self.subTest(case=name):
                with self.assertRaisesRegex(
                    ValueError, "prepared direct provider evidence is invalid"
                ):
                    validate_prepared_operational_authority(rehash(tampered))


class AddonOptionsLockTests(_Root):
    async def test_the_addon_is_held_exclusively_under_the_restart_key(self):
        context = make_context(self.root / "restart", RESTART_ADDON)
        restart = await prepare_context(context)
        restart_key = next(
            item.key
            for item in context.adapter.lock_requests(restart)
            if item.mode.value == "exclusive"
        )
        context, prepared = await self.prepared()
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
        self.assertEqual(held.reason_codes, ("installed_addon_set_addon_options",))
        self.assertEqual(held.key, restart_key)
        self.assertEqual(prepared.selective_hold_keys, ("addon:local_example",))

    def test_the_legacy_conflict_map_holds_the_addon_exclusively(self):
        # T15: a pre-F3 task conflicts with an options write on the same key.
        stub = SimpleNamespace(_merge_lock_mode=F3RuntimeIntegration._merge_lock_mode)
        plan = SimpleNamespace(
            contract_version=3,
            operation=ChangeOperation.SET_ADDON_OPTIONS,
            target_id="local_example",
        )
        modes = F3RuntimeIntegration._legacy_plan_lock_modes(stub, plan, ())
        self.assertEqual(modes["addon:local_example"], LockMode.EXCLUSIVE)
        self.assertEqual(modes["home_assistant:core"], LockMode.SHARED)


class AddonOptionsPreflightTests(_Root):
    async def preflight(self, change=None):
        context, prepared = await self.prepared()
        if change is not None:
            prepared = change(context.lifecycle.baseline, prepared) or prepared
        strategy = context.adapter.strategies[SET_ADDON_OPTIONS]
        result = await strategy.preflight_evidence(prepared)
        return context, result

    async def test_the_unchanged_state_is_eligible(self):
        _context, (eligible, code, fields, _fresh) = await self.preflight()
        self.assertEqual((eligible, code, fields), (True, "eligible", ()))

    async def test_moved_options_or_a_new_process_are_stale(self):
        def full_digest(baseline, _prepared):
            baseline["options"]["full_digest"] = "0" * 64

        def withheld_digest(baseline, _prepared):
            baseline["options"]["withheld_digest"] = "0" * 64

        def schema(baseline, _prepared):
            baseline["options"]["schema_digest"] = "0" * 64

        def process(baseline, _prepared):
            baseline["process_instance_id"] = "process-after"

        def unplanned(_baseline, prepared):
            planned = prepared.baseline
            planned.pop("options")
            return replace(prepared, baseline_json=canonical_json(planned))

        for name, change in (
            ("full_digest", full_digest),
            ("withheld_digest", withheld_digest),
            ("schema_digest", schema),
            ("process_restarted", process),
            ("planned_options_missing", unplanned),
        ):
            with self.subTest(case=name):
                context, (eligible, code, fields, _fresh) = await self.preflight(
                    change
                )
                self.assertEqual(
                    (eligible, code, fields),
                    (False, "stale_baseline", ("addon_options",)),
                )
                self.assertEqual(context.lifecycle.provider_dispatches, 0)

    async def test_a_moved_identity_or_target_class_is_stale(self):
        def version(baseline, _prepared):
            baseline["addon"]["version"] = "9.9.9"

        def target_class(baseline, _prepared):
            baseline["target_class"] = "self_addon"

        for name, change in (("version", version), ("target_class", target_class)):
            with self.subTest(case=name):
                context, (eligible, code, fields, _fresh) = await self.preflight(
                    change
                )
                self.assertEqual(
                    (eligible, code, fields),
                    (False, "stale_baseline", ("addon_identity",)),
                )

    async def test_other_provider_evidence_is_a_contract_mismatch(self):
        context, prepared = await self.prepared()
        context.lifecycle.evidence = supervisor_addons.provider_evidence("restart")
        strategy = context.adapter.strategies[SET_ADDON_OPTIONS]
        eligible, code, fields, _fresh = await strategy.preflight_evidence(prepared)
        self.assertEqual(
            (eligible, code, fields),
            (False, "exact_contract_mismatch", ("provider_contract",)),
        )


    async def test_other_argument_constraints_are_a_contract_mismatch(self):
        # A1-08: the argument constraints are part of the provider contract.
        context, prepared = await self.prepared()
        evidence = supervisor_addons.provider_evidence("set_addon_options")
        evidence["argument_constraints"] = {
            **evidence["argument_constraints"],
            "arbitrary_arguments_allowed": True,
        }
        context.lifecycle.evidence = evidence
        strategy = context.adapter.strategies[SET_ADDON_OPTIONS]
        eligible, code, fields, _fresh = await strategy.preflight_evidence(prepared)
        self.assertEqual(
            (eligible, code, fields),
            (False, "exact_contract_mismatch", ("provider_contract",)),
        )

class AddonOptionsOutcomeTests(_Root):
    async def run_once(self, behavior="success", *, observe_twice=False):
        context, prepared = await self.prepared()
        context.lifecycle.behavior = behavior
        strategy = context.adapter.strategies[SET_ADDON_OPTIONS]
        dispatched = await strategy.dispatch(prepared, before_dispatch=no_hook)
        observed = await strategy.observe(
            prepared,
            provider_response_received=dispatched.response_received,
            recovering=False,
            evidence=None,
        )
        return context, prepared, strategy, dispatched, observed

    async def test_ok_verifies_and_keeps_the_descriptor_in_process(self):
        _context, prepared, strategy, dispatched, observed = await self.run_once()
        self.assertIs(dispatched.response_received, True)
        self.assertEqual(dispatched.diagnostic_code, "provider_response_received")
        self.assertEqual(observed.status, "verified")
        descriptor = strategy.rollback_descriptor(prepared.plan_id)
        self.assertEqual(descriptor["kind"], "addon_options_rollback")
        # A copy: the caller cannot change what the strategy keeps.
        descriptor["slug"] = "other"
        self.assertEqual(
            strategy.rollback_descriptor(prepared.plan_id)["slug"], "local_example"
        )

    async def test_a_definitive_refusal_is_read_back_without_a_descriptor(self):
        _context, prepared, strategy, dispatched, observed = await self.run_once(
            "confirmed_rejection"
        )
        self.assertIs(dispatched.response_received, True)
        self.assertEqual(dispatched.diagnostic_code, "provider_rejection_confirmed")
        self.assertEqual(observed.status, "failed")
        self.assertEqual(observed.mismatch_fields, ("supervisor_refused",))
        self.assertIsNone(strategy.rollback_descriptor(prepared.plan_id))

    async def test_a_lost_answer_is_ambiguous_even_if_the_write_landed(self):
        for behavior in ("response_lost_before_effect", "response_lost_after_effect"):
            with self.subTest(behavior=behavior):
                (
                    _context,
                    prepared,
                    strategy,
                    dispatched,
                    observed,
                ) = await self.run_once(behavior)
                self.assertIs(dispatched.response_received, False)
                self.assertEqual(dispatched.diagnostic_code, "provider_response_lost")
                self.assertEqual(observed.status, "failed")
                self.assertEqual(
                    observed.mismatch_fields, ("dispatch_outcome_unknown",)
                )
                self.assertIsNone(strategy.rollback_descriptor(prepared.plan_id))

    async def test_only_an_ok_write_keeps_a_descriptor(self):
        # The strategy's own rule, not only the gateway's: a descriptor in a
        # read-back after an unknown or refused write is never kept.
        for behavior in ("response_lost_after_effect", "confirmed_rejection"):
            with self.subTest(behavior=behavior):
                context, prepared = await self.prepared(behavior)
                context.lifecycle.behavior = behavior
                strategy = context.adapter.strategies[SET_ADDON_OPTIONS]
                original = context.lifecycle.verify_addon_options

                async def with_descriptor(*args, _original=original, **kwargs):
                    result = dict(await _original(*args, **kwargs))
                    result["evidence"] = {
                        **dict(result.get("evidence") or {}),
                        "rollback_descriptor": {
                            "kind": "addon_options_rollback",
                            "slug": prepared.target.target_id,
                        },
                    }
                    return result

                context.lifecycle.verify_addon_options = with_descriptor
                dispatched = await strategy.dispatch(prepared, before_dispatch=no_hook)
                observed = await strategy.observe(
                    prepared,
                    provider_response_received=dispatched.response_received,
                    recovering=False,
                    evidence=None,
                )
                self.assertEqual(observed.status, "failed")
                self.assertIsNone(strategy.rollback_descriptor(prepared.plan_id))

    async def test_an_unknown_gateway_outcome_is_treated_as_ambiguous(self):
        context, prepared = await self.prepared()
        strategy = context.adapter.strategies[SET_ADDON_OPTIONS]

        async def odd(slug, **_kwargs):
            await _kwargs["before_dispatch"]()
            return SimpleNamespace(outcome="applied", response={}, binding=None)

        context.lifecycle.dispatch_addon_options = odd
        context.lifecycle.simulated_effects = 1
        dispatched = await strategy.dispatch(prepared, before_dispatch=no_hook)
        self.assertIs(dispatched.response_received, False)
        observed = await strategy.observe(
            prepared, provider_response_received=False, recovering=False, evidence=None
        )
        self.assertEqual(observed.mismatch_fields, ("dispatch_outcome_unknown",))
        self.assertIsNone(strategy.rollback_descriptor(prepared.plan_id))

    async def test_a_refusal_before_the_send_raises_with_nothing_sent(self):
        context, prepared = await self.prepared()
        context.lifecycle.behavior = "refused_before_send"
        strategy = context.adapter.strategies[SET_ADDON_OPTIONS]
        with self.assertRaises(Exception):
            await strategy.dispatch(prepared, before_dispatch=no_hook)
        self.assertEqual(context.lifecycle.provider_dispatches, 0)

    async def test_a_new_process_observes_unknown_state(self):
        # Nothing remembered: the read-back is told the outcome is unknown.
        context, prepared = await self.prepared()
        context.lifecycle.simulated_effects = 1
        strategy = context.adapter.strategies[SET_ADDON_OPTIONS]
        observed = await strategy.observe(
            prepared, provider_response_received=True, recovering=True, evidence=None
        )
        self.assertEqual(observed.mismatch_fields, ("dispatch_outcome_unknown",))
        self.assertIsNone(strategy.rollback_descriptor(prepared.plan_id))

    async def test_an_unreadable_add_on_stays_pending(self):
        context, prepared = await self.prepared()
        strategy = context.adapter.strategies[SET_ADDON_OPTIONS]
        await strategy.dispatch(prepared, before_dispatch=no_hook)
        context.lifecycle.behavior = "observation_unavailable"
        observed = await strategy.observe(
            prepared, provider_response_received=True, recovering=False, evidence=None
        )
        self.assertEqual(observed.status, "pending")
        self.assertIs(observed.provider_reachable, False)
        # The outcome is kept for the next read-back.
        context.lifecycle.behavior = "success"
        observed = await strategy.observe(
            prepared, provider_response_received=True, recovering=False, evidence=None
        )
        self.assertEqual(observed.status, "verified")
        self.assertEqual(context.lifecycle.provider_dispatches, 1)

    def test_the_process_memory_is_bounded(self):
        store: dict = {}
        for index in range(MAX_OPTIONS_PROCESS_ENTRIES + 5):
            AddonOptionsOperationStrategy._remember(store, f"plan-{index}", index)
        self.assertEqual(len(store), MAX_OPTIONS_PROCESS_ENTRIES)
        self.assertNotIn("plan-0", store)
        self.assertIn(f"plan-{MAX_OPTIONS_PROCESS_ENTRIES + 4}", store)


if __name__ == "__main__":
    unittest.main()
