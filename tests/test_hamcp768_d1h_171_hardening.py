"""HAMCP-768 D1h: the HAMCP-171 hardening (D52), with Codex r3's H1 and H4.

One ``ValidationContext`` (the sensitive values, the secret-path
generation and the known-secret set generation, with an HMAC digest of all
three) is captured once per health scan,
list page, projection pass, acknowledgement read and sync health build, and
every derived result is bound to it. A lifecycle transition found by health
or the plan list re-runs the safety detector on the exact object about to be
written, with the context checked before and after (H1). Inspection paths,
the cooperative projection rebuild and the stale records view, never reach a
lifecycle write (H4).

Rotation is one input at a time: rebinding ``sensitive_values`` to an equal
but new tuple, a synthetic secret-path reconfiguration
(``secret_paths.reset()``, which moves the generation and adds no fragment),
or a synthetic known-secret set reconfiguration (``secret_set.reset()``,
which moves its generation and adds no value).
Synthetic fixtures only.
"""

from __future__ import annotations

import ast
import asyncio
from contextlib import ExitStack, contextmanager
from copy import deepcopy
from datetime import timedelta
import hashlib
import inspect
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
BETA_DIR = ROOT / "hass_mcp_engineering_beta"
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(BETA_DIR))

from ha_mcp_engineering import secret_paths, secret_set  # noqa: E402
from ha_mcp_engineering.errors import ErrorCode, GovernanceError  # noqa: E402
from ha_mcp_engineering.f3_runtime.health_scan import HealthScanFence  # noqa: E402
from ha_mcp_engineering import paging  # noqa: E402
from ha_mcp_engineering.governance import service as service_module  # noqa: E402
from ha_mcp_engineering.governance.models import PlanStatus  # noqa: E402
from ha_mcp_engineering.governance.service import (  # noqa: E402
    ChangeGovernanceService,
    ValidationContextSuperseded,
)
from ha_mcp_engineering.governance.storage import (  # noqa: E402
    ChangePlanRepository,
    ChangePlanStorageError,
)
from tests.test_beta26_plan_store_scaling import (  # noqa: E402
    _write_terminal_history,
)
from tests.test_dev14_configuration_plans import (  # noqa: E402
    ConfigurationPlanTestCase,
)
from tests.test_governance import CURRENT, Clock, FakeGateway  # noqa: E402
from tests import test_hamcp253_round2_corrections as round2  # noqa: E402
from tests.test_hamcp253_record_acknowledgement_web import (  # noqa: E402
    Hamcp253IngressCase,
)
from tests.test_hamcp253_round1_corrections import (  # noqa: E402
    UNRECOGNIZED,
    rewrite_json,
)
from tests.test_hamcp626_list_plans_budget import _freeze_clock  # noqa: E402

S = ChangeGovernanceService
SERVICE_SOURCE = Path(inspect.getsourcefile(service_module))
PACKAGE = BETA_DIR / "ha_mcp_engineering"
KINDS = ("values", "path_generation", "set_generation")
SUPERSEDED = {"reason": "health_snapshot_superseded"}
APPLY_HELPERS = (
    "_apply_plan_expiration_state",
    "_apply_terminal_challenge_invalidation_state",
    "_apply_challenge_expiration_state",
)
TRANSITION_HELPERS = (
    "_expire_if_needed",
    "_invalidate_terminal_challenge_if_needed",
    "_expire_challenge_if_needed",
)


def rotate(service: ChangeGovernanceService, kind: str) -> None:
    """Move one input of the validation context."""

    if kind == "values":
        values = service.sensitive_values
        assert values, "an empty tuple is a singleton; rotation needs values"
        service.sensitive_values = tuple(list(values))
        assert service.sensitive_values is not values
    elif kind == "path_generation":
        secret_paths.reset()
    else:
        assert kind == "set_generation", kind
        secret_set.reset()


def _sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


class SideEffects:
    """Counts every lifecycle mutation and persistence side effect."""

    def __init__(self, test: unittest.TestCase, service: ChangeGovernanceService):
        self.counts: dict[str, int] = {}
        stack = ExitStack()
        test.addCleanup(stack.close)
        for name in APPLY_HELPERS:
            original = getattr(S, name)
            stack.enter_context(patch.object(
                S, name, staticmethod(self._counting(name, original))
            ))
        for name in ("_record", "_project_plan_event_to_task"):
            original = getattr(S, name)
            stack.enter_context(patch.object(
                S, name, self._counting(name, original)
            ))
        stack.enter_context(patch.object(
            service.repository, "save",
            self._counting("save", service.repository.save),
        ))
        stack.enter_context(patch.object(
            service_module, "log_event",
            self._counting("log_event", service_module.log_event),
        ))
        self.stack = stack

    def _counting(self, name, original):
        self.counts.setdefault(name, 0)

        def counted(*args, **kwargs):
            self.counts[name] += 1
            return original(*args, **kwargs)

        return counted

    def mutations(self) -> dict[str, int]:
        return {
            name: count for name, count in self.counts.items()
            if name != "log_event" and count
        }


class _Lifecycle(ConfigurationPlanTestCase):
    """Synthetic plans with a due lifecycle transition, on a test clock."""

    async def asyncSetUp(self):
        await super().asyncSetUp()
        self.clock = Clock()
        self.clock.value = self.service.now()
        self.service.now = self.clock
        self.addCleanup(secret_paths.reset)
        self.addCleanup(secret_set.reset)

    async def plan(self) -> dict:
        return await self.create_automation_plan()

    async def due_plan_expiry(self) -> str:
        plan = await self.plan()
        self.clock.advance(hours=3)
        return plan["plan_id"]

    async def pending_challenge(self) -> str:
        plan = await self.plan()
        self.service.approve(plan["plan_id"], plan["plan_hash"])
        return plan["plan_id"]

    async def due_challenge_expiry(self) -> str:
        plan_id = await self.pending_challenge()
        self.clock.advance(minutes=61)
        return plan_id

    async def terminal_pending_challenge(self) -> str:
        """A terminal plan that still stores a pending challenge."""

        plan_id = await self.pending_challenge()
        stored = self.repository.get(plan_id)
        stored.status = PlanStatus.REJECTED
        self.repository.save(stored)
        return plan_id

    FIXTURES = {
        "plan_expiry": ("due_plan_expiry", "_apply_plan_expiration_state"),
        "challenge_expiry": (
            "due_challenge_expiry", "_apply_challenge_expiration_state"),
        "terminal_invalidation": (
            "terminal_pending_challenge",
            "_apply_terminal_challenge_invalidation_state"),
    }

    def assert_refused(self, raised) -> None:
        self.assertIsInstance(raised.exception, GovernanceError)
        self.assertEqual(raised.exception.code, ErrorCode.CHANGE_PLAN_STORAGE_ERROR)
        self.assertEqual(raised.exception.details, SUPERSEDED)

    @contextmanager
    def hook_spy(self):
        calls: list[str] = []
        original = S._before_lifecycle_write

        def spy(service, plan, *args, **kwargs):
            calls.append(plan.plan_id)
            return original(service, plan, *args, **kwargs)

        with patch.object(S, "_before_lifecycle_write", spy):
            yield calls

    def reset_store(self) -> None:
        """A fresh service over the same records: no warm state."""

        service = ChangeGovernanceService(
            ChangePlanRepository(self.root / "plans"),
            self.gateway,
            self.service.audit,
            now=self.clock,
            sensitive_values=self.service.sensitive_values,
        )
        self.repository = service.repository
        self.service = service


class LifecycleHookTests(_Lifecycle):
    async def test_context_rotation_inside_pretransition_scan_refuses_before_mutation(self):
        """H1a: the detector rotates on return; the hook's step 4 refuses."""

        plan_id = await self.due_plan_expiry()
        for kind in KINDS:
            with self.subTest(kind=kind):
                path = self.repository._path(plan_id)
                before_bytes = _sha(path)
                plan = self.repository.get(plan_id)
                before = deepcopy(plan)
                ctx = self.service._capture_validation_context()
                armed = []
                original = service_module._require_safe_persisted_plan

                def detector(*args, **kwargs):
                    result = original(*args, **kwargs)
                    if armed:
                        armed.clear()
                        rotate(self.service, kind)
                    return result

                effects = SideEffects(self, self.service)
                with patch.object(
                    service_module, "_require_safe_persisted_plan", detector
                ):
                    armed.append(True)
                    with self.assertRaises(ValidationContextSuperseded):
                        self.service._resolve_lifecycle(
                            plan,
                            before_persist=lambda: self.service._before_lifecycle_write(
                                plan, ctx
                            ),
                        )
                effects.stack.close()
                self.assertEqual(effects.mutations(), {})
                self.assertEqual(plan, before)
                self.assertEqual(_sha(path), before_bytes)

    async def test_context_rotation_inside_health_hook_scan_refuses(self):
        """H1a through async health: nothing is written, health refuses."""

        for kind in KINDS:
            with self.subTest(kind=kind):
                plan_id = await self.due_plan_expiry()
                path = self.repository._path(plan_id)
                before_bytes = _sha(path)
                armed = []
                original_hook = S._before_lifecycle_write
                original = service_module._require_safe_persisted_plan

                def hook(service, plan, *args, **kwargs):
                    armed.append(True)
                    try:
                        return original_hook(service, plan, *args, **kwargs)
                    finally:
                        armed.clear()

                def detector(*args, **kwargs):
                    result = original(*args, **kwargs)
                    if armed:
                        armed.clear()
                        rotate(self.service, kind)
                    return result

                effects = SideEffects(self, self.service)
                with patch.object(S, "_before_lifecycle_write", hook), patch.object(
                    service_module, "_require_safe_persisted_plan", detector
                ):
                    with self.assertRaises(GovernanceError) as raised:
                        await self.service.async_health_summary()
                effects.stack.close()
                self.assert_refused(raised)
                self.assertEqual(effects.mutations(), {})
                self.assertEqual(_sha(path), before_bytes)

    async def test_each_transition_helper_calls_hook_before_mutation(self):
        """17a1-17a3, 17b: once, after the decision, before any change."""

        class Stop(Exception):
            pass

        for fixture, (make, apply_name) in self.FIXTURES.items():
            with self.subTest(fixture=fixture, outcome="refused"):
                self.reset_store()
                plan_id = await getattr(self, make)()
                plan = self.repository.get(plan_id)
                before = deepcopy(plan)
                effects = SideEffects(self, self.service)
                seen: list[dict[str, int]] = []

                def refuse():
                    seen.append(dict(effects.counts))
                    raise Stop()

                with self.assertRaises(Stop):
                    self.service._resolve_lifecycle(plan, before_persist=refuse)
                effects.stack.close()
                self.assertEqual(len(seen), 1)
                self.assertEqual(
                    {name: count for name, count in seen[0].items() if count}, {}
                )
                self.assertEqual(effects.mutations(), {})
                self.assertEqual(plan, before)
            with self.subTest(fixture=fixture, outcome="allowed"):
                plan = self.repository.get(plan_id)
                effects = SideEffects(self, self.service)
                calls: list[int] = []
                self.service._resolve_lifecycle(
                    plan, before_persist=lambda: calls.append(1)
                )
                effects.stack.close()
                self.assertEqual(calls, [1])
                self.assertEqual(effects.counts[apply_name], 1)

    async def test_an_ordinary_read_with_nothing_due_never_calls_the_hook(self):
        plan = self.repository.get((await self.plan())["plan_id"])
        calls: list[int] = []
        self.assertEqual(
            self.service._resolve_lifecycle(
                plan, before_persist=lambda: calls.append(1)
            ),
            (False, False),
        )
        self.assertEqual(calls, [])

    async def stage(self, fixture: str, *, warm: bool) -> None:
        """Make ``fixture`` due; ``warm`` runs async health before it is due."""

        if fixture == "terminal_invalidation":
            # Due as soon as it is stored: there is no earlier warm state.
            await self.terminal_pending_challenge()
            return
        if fixture == "plan_expiry":
            await self.plan()
        else:
            await self.pending_challenge()
        if warm:
            await self.service.async_health_summary()
        if fixture == "plan_expiry":
            self.clock.advance(hours=3)
        else:
            self.clock.advance(minutes=61)

    async def test_health_hit_and_miss_revalidate_before_lifecycle_write(self):
        """17d, 17f, 17g, 30: every consumer that resolves lifecycle hooks it."""

        async def async_hit():
            result = await self.service.async_health_summary()
            self.assertGreaterEqual(
                result["plan_store_scaling"]["safety_verdict_cache"]["last_run"]["hits"], 1
            )
            return result

        consumers = {
            "async_miss": (False, self.service_call("async_health_summary")),
            "async_hit": (True, async_hit),
            "sync_health": (False, self.service_call("health_summary")),
            "sync_list": (False, self.service_call("list_plans")),
            "async_list": (False, self.service_call("async_list_plans")),
        }
        for fixture, (_, apply_name) in self.FIXTURES.items():
            for name, (warm, run) in consumers.items():
                if warm and fixture == "terminal_invalidation":
                    continue
                with self.subTest(fixture=fixture, consumer=name):
                    self.reset_store()
                    await self.stage(fixture, warm=warm)
                    with self.hook_spy() as calls:
                        effects = SideEffects(self, self.service)
                        await run()
                        effects.stack.close()
                    self.assertEqual(len(calls), 1)
                    self.assertEqual(effects.counts[apply_name], 1)
                    self.assertEqual(effects.counts["save"], 1)

    def service_call(self, name: str):
        """Call ``name`` on whichever service the test holds at run time."""

        async def run():
            result = getattr(self.service, name)()
            return await result if asyncio.iscoroutine(result) else result

        return run

    async def test_health_rotation_immediately_before_hook_refuses(self):
        """17e: a rotation inside the expiry decision, after checkpoint (c)."""

        for kind in KINDS:
            with self.subTest(kind=kind):
                self.reset_store()
                await self.due_plan_expiry()
                detector_after: list[int] = []
                rotated: list[int] = []
                original_applies = S._plan_expiration_applies
                original_resolve = S._resolve_lifecycle
                original = service_module._require_safe_persisted_plan
                resolving: list[int] = []

                def resolve(service, plan, **kwargs):
                    resolving.append(1)
                    try:
                        return original_resolve(service, plan, **kwargs)
                    finally:
                        resolving.pop()

                def applies(service, plan):
                    due = original_applies(service, plan)
                    if due and resolving and not rotated:
                        rotated.append(1)
                        rotate(self.service, kind)
                    return due

                def detector(*args, **kwargs):
                    if rotated:
                        detector_after.append(1)
                    return original(*args, **kwargs)

                effects = SideEffects(self, self.service)
                with patch.object(S, "_resolve_lifecycle", resolve), patch.object(
                    S, "_plan_expiration_applies", applies
                ), patch.object(
                    service_module, "_require_safe_persisted_plan", detector
                ):
                    with self.assertRaises(GovernanceError) as raised:
                        await self.service.async_health_summary()
                effects.stack.close()
                self.assert_refused(raised)
                self.assertEqual(rotated, [1])
                self.assertEqual(detector_after, [])
                self.assertEqual(effects.mutations(), {})


class _Health(_Lifecycle):
    PLANS = 3

    async def asyncSetUp(self):
        await super().asyncSetUp()
        self.plan_ids = [(await self.plan())["plan_id"] for _ in range(self.PLANS)]

    async def refused(self, call=None):
        with self.assertRaises(GovernanceError) as raised:
            await (call or self.service.async_health_summary)()
        self.assert_refused(raised)
        return raised.exception


class HealthContextTests(_Health):
    async def test_secret_path_generation_change_misses_every_171_entry(self):
        """1a: the 171 key carries the digest, which covers the generation."""

        def run():
            return self.service._safety_verdict_last_run

        await self.service.async_health_summary()
        await self.service.async_health_summary()
        self.assertEqual(run()["hits"], self.PLANS)
        secret_paths.reset()
        await self.service.async_health_summary()
        self.assertEqual(run()["hits"], 0)
        self.assertEqual(run()["misses"], self.PLANS)

    async def test_secret_set_generation_change_misses_every_171_entry(self):
        """Mx7: the digest covers the known-secret set generation too."""

        def run():
            return self.service._safety_verdict_last_run

        await self.service.async_health_summary()
        await self.service.async_health_summary()
        self.assertEqual(run()["hits"], self.PLANS)
        secret_set.reset()
        await self.service.async_health_summary()
        self.assertEqual(run()["hits"], 0)
        self.assertEqual(run()["misses"], self.PLANS)
        # Control: with nothing moved, every entry hits again.
        await self.service.async_health_summary()
        self.assertEqual(run()["hits"], self.PLANS)

    async def test_health_worker_receives_captured_values(self):
        """14d/29b: the worker validates under the captured tuple."""

        captured = self.service.sensitive_values
        received: list[tuple[str, ...]] = []
        original_worker = service_module._validate_health_records
        original_lookup = S._safety_verdict_lookup

        def worker(plans, values):
            received.append(values)
            return original_worker(plans, values)

        def lookup(service, *args, **kwargs):
            rotate(service, "values")
            return original_lookup(service, *args, **kwargs)

        with patch.object(service_module, "_validate_health_records", worker), \
                patch.object(S, "_safety_verdict_lookup", lookup):
            await self.refused()
        self.assertEqual(len(received), 1)
        self.assertIs(received[0], captured)

    async def test_rotation_inside_worker_stores_no_verdict(self):
        """(a): nothing is stored under a context that moved in the worker."""

        for kind in KINDS:
            with self.subTest(kind=kind):
                self.reset_store()
                stored: list[int] = []
                original_worker = service_module._validate_health_records
                original_store = S._safety_verdict_store

                def worker(plans, values):
                    result = original_worker(plans, values)
                    rotate(self.service, kind)
                    return result

                def store(service, *args, **kwargs):
                    stored.append(1)
                    return original_store(service, *args, **kwargs)

                with patch.object(service_module, "_validate_health_records", worker), \
                        patch.object(S, "_safety_verdict_store", store):
                    await self.refused()
                self.assertEqual(stored, [])
                self.assertEqual(self.service._safety_verdict_cache, {})

    async def test_a_worker_failure_under_a_moved_set_is_the_superseded_refusal(self):
        """C1: a worker failure after the set moved names the stale context,
        not unsafe content; with nothing moved it keeps its own reason."""

        unsafe = {"reason": "unsafe_persisted_configuration_plan"}

        def failing(move: bool):
            def worker(plans, values):
                if move:
                    rotate(self.service, "set_generation")
                # The real worker's refusal, as a memo/sanitizer mismatch
                # across a set move would give it.
                raise GovernanceError(
                    ErrorCode.CHANGE_PLAN_STORAGE_ERROR, details=dict(unsafe)
                )

            return worker

        for move, expected in ((True, SUPERSEDED), (False, unsafe)):
            with self.subTest(move=move):
                self.reset_store()
                with patch.object(
                    service_module, "_validate_health_records", failing(move)
                ):
                    with self.assertRaises(GovernanceError) as raised:
                        await self.service.async_health_summary()
                self.assertEqual(
                    raised.exception.code, ErrorCode.CHANGE_PLAN_STORAGE_ERROR
                )
                self.assertEqual(raised.exception.details, expected)
                self.assertEqual(self.service._safety_verdict_cache, {})
        # The next call validates under the new context and answers.
        await self.service.async_health_summary()

    async def test_rotation_at_plan_yield_stops_the_scan(self):
        """(c): no plan after the rotation point reaches lifecycle."""

        for kind in KINDS:
            with self.subTest(kind=kind):
                self.reset_store()
                resolved: list[str] = []
                original = S._resolve_lifecycle

                def resolve(service, plan, **kwargs):
                    resolved.append(plan.plan_id)
                    if len(resolved) == 1:
                        rotate(service, kind)
                    return original(service, plan, **kwargs)

                published = self.service._health_cache
                with patch.object(S, "_resolve_lifecycle", resolve):
                    await self.refused()
                self.assertEqual(len(resolved), 1)
                self.assertIs(self.service._health_cache, published)
                self.assertIsNone(self.service._health_cache_key)

    async def test_rotation_inside_f3_health_refuses(self):
        """(e): a move in the last await before the overlay; no overlay runs."""

        for kind in KINDS:
            with self.subTest(kind=kind):
                self.reset_store()
                overlays: list[int] = []
                verifies: list[int] = []
                original_verify = HealthScanFence.verify_files
                original_overlay = S._health_summary_overlay

                async def verify(fence, *args, **kwargs):
                    result = await original_verify(fence, *args, **kwargs)
                    verifies.append(1)
                    if len(verifies) == 2:
                        rotate(self.service, kind)
                    return result

                def overlay(service, *args, **kwargs):
                    overlays.append(1)
                    return original_overlay(service, *args, **kwargs)

                with patch.object(HealthScanFence, "verify_files", verify), \
                        patch.object(S, "_health_summary_overlay", overlay):
                    await self.refused()
                self.assertEqual(len(verifies), 2)
                self.assertEqual(overlays, [])

    async def test_a_projection_publish_in_the_last_await_is_superseded(self):
        """761 R1-04: a publish that clears the aggregate during the last
        await, with the context unchanged, is the superseded refusal (never
        a TypeError); the next call serves."""

        for warm in (False, True):
            with self.subTest(warm=warm):
                self.reset_store()
                if warm:
                    await self.service.async_health_summary()
                overlays: list[int] = []
                verifies: list[int] = []
                original_verify = HealthScanFence.verify_files
                original_overlay = S._health_summary_overlay

                async def verify(fence, *args, **kwargs):
                    result = await original_verify(fence, *args, **kwargs)
                    verifies.append(1)
                    if len(verifies) == 2:
                        service = self.service
                        # What the background projection pass publishes.
                        service._publish_projection_index(
                            dict(service._projection_failure_index),
                            dict(service._historical_policy_projection_index),
                            service._capture_validation_context(),
                        )
                    return result

                def overlay(service, *args, **kwargs):
                    overlays.append(1)
                    return original_overlay(service, *args, **kwargs)

                with patch.object(HealthScanFence, "verify_files", verify), \
                        patch.object(S, "_health_summary_overlay", overlay):
                    await self.refused()
                self.assertEqual(
                    self.service._health_incremental_last_run["assembly"],
                    "reused" if warm else "rebuilt",
                )
                self.assertEqual(len(verifies), 2)
                self.assertEqual(overlays, [])
                self.assertIsNone(self.service._health_cache_key)
                summary = await self.service.async_health_summary()
                self.assertIn("plan_store_scaling", summary)

    async def test_rotation_after_overlay_refuses(self):
        """(f): nothing leaves under a context that moved after the overlay."""

        for kind in KINDS:
            with self.subTest(kind=kind):
                self.reset_store()
                original = S._health_summary_overlay

                def overlay(service, *args, **kwargs):
                    result = original(service, *args, **kwargs)
                    rotate(service, kind)
                    return result

                with patch.object(S, "_health_summary_overlay", overlay):
                    await self.refused()
                self.assertIsNone(self.service._health_cache_key)

    async def test_rotation_during_overlay_withholds_the_aggregate(self):
        """31: the overlay's own check, through sync health (no checkpoint f)."""

        for kind in KINDS:
            with self.subTest(kind=kind):
                self.reset_store()
                original = S._apply_acknowledgement_health
                fired: list[int] = []

                def acknowledgement(service, summary):
                    result = original(service, summary)
                    if not fired:
                        fired.append(1)
                        rotate(service, kind)
                    return result

                with patch.object(S, "_apply_acknowledgement_health", acknowledgement):
                    with self.assertRaises(GovernanceError) as raised:
                        self.service.health_summary()
                self.assert_refused(raised)
                text = repr(raised.exception) + json.dumps(raised.exception.details)
                for plan_id in self.plan_ids:
                    self.assertNotIn(plan_id, text)
                self.assertIsNone(self.service._health_cache_key)
                # The next call rebuilds under the current context and serves.
                summary = self.service.health_summary()
                self.assertIn("plan_store_scaling", summary)

    async def test_a_cached_aggregate_is_not_reused_after_rotation(self):
        """24b: the aggregate's reuse needs its stored context current."""

        for kind in KINDS:
            with self.subTest(kind=kind):
                self.reset_store()
                self.service.health_summary()
                self.assertFalse(self.service._health_cache_needs_rebuild(
                    self.service._health_cache_key
                ))
                rotate(self.service, kind)
                self.assertTrue(self.service._health_cache_needs_rebuild(
                    self.service._health_cache_key
                ))

    async def test_assembly_memo_is_restored_only_under_the_scan_context(self):
        """24d: the fingerprint carries the scan's digest."""

        for reconfigure in (secret_paths.reset, secret_set.reset):
            with self.subTest(reconfigure=reconfigure.__module__):
                await self.service.async_health_summary()
                await self.service.async_health_summary()
                self.assertEqual(
                    self.service._health_incremental_last_run["assembly"],
                    "reused",
                )
                reconfigure()
                await self.service.async_health_summary()
                self.assertEqual(
                    self.service._health_incremental_last_run["assembly"],
                    "rebuilt",
                )

    async def test_acknowledgement_memo_misses_after_rotation(self):
        """24a: the acknowledgement memo key gains the context digest."""

        reads: list[int] = []
        original = self.service.acknowledgements.read

        def read(*args, **kwargs):
            reads.append(1)
            return original(*args, **kwargs)

        with patch.object(self.service.acknowledgements, "read", read):
            first = self.service._acknowledgement_health()
            self.service._acknowledgement_health()
            self.assertEqual(len(reads), 1)
            secret_paths.reset()
            self.assertEqual(self.service._acknowledgement_health(), first)
            self.assertEqual(len(reads), 2)
            secret_set.reset()
            self.assertEqual(self.service._acknowledgement_health(), first)
            self.assertEqual(len(reads), 3)
            # The read-only (Ingress) branch never rebuilds the index, so a
            # context change leaves every other key input unchanged there:
            # only the digest tells the memo the screen moved. (Above, the
            # rebuild after the change also moves the store generation.)
            # Off the loop: on it, a stale index leaves the plans unlisted
            # (HAMCP-738 J-D1a); ProjectionCurrencyTests covers that.
            async def health():
                return await asyncio.to_thread(
                    self.service.stuck_governance_records
                )

            self.assertEqual(await health(), first)
            self.assertEqual(len(reads), 3)
            generations = (
                self.service.repository.generation,
                self.service.task_repository.generation,
            )
            self.service.sensitive_values = (
                *self.service.sensitive_values, "synthetic-rotated-value"
            )
            self.assertEqual(await health(), first)
            self.assertEqual(
                (
                    self.service.repository.generation,
                    self.service.task_repository.generation,
                ),
                generations,
            )
            self.assertEqual(len(reads), 4)

    async def test_sync_health_build_refuses_a_superseded_history(self):
        """The sync build's own capture: a move during resolution refuses."""

        for kind in KINDS:
            with self.subTest(kind=kind):
                self.reset_store()
                await self.due_plan_expiry()
                original = S._require_v2_persisted_plan_safe

                def detector(service, plan, values=None):
                    result = original(service, plan, values)
                    if values is not None:
                        rotate(service, kind)
                    return result

                effects = SideEffects(self, self.service)
                with patch.object(S, "_require_v2_persisted_plan_safe", detector):
                    with self.assertRaises(GovernanceError) as raised:
                        self.service.health_summary()
                effects.stack.close()
                self.assert_refused(raised)
                self.assertEqual(effects.mutations(), {})


class EmptyStoreTests(_Lifecycle):
    async def test_rotation_inside_verify_files_with_no_plans_publishes_no_assembly(self):
        """(b): with no plans, the last guard before assembly publishes."""

        for kind in KINDS:
            with self.subTest(kind=kind):
                self.reset_store()
                original = HealthScanFence.verify_files
                fired: list[int] = []

                async def verify(fence, *args, **kwargs):
                    result = await original(fence, *args, **kwargs)
                    if not fired:
                        fired.append(1)
                        rotate(self.service, kind)
                    return result

                published = self.service._health_cache
                with patch.object(HealthScanFence, "verify_files", verify):
                    with self.assertRaises(GovernanceError) as raised:
                        await self.service.async_health_summary()
                self.assert_refused(raised)
                self.assertEqual(fired, [1])
                self.assertIs(self.service._health_cache, published)
                self.assertIsNone(self.service._health_cache_key)
                self.assertIsNone(self.service._health_assembly_memo)


class PrewarmTests(_Health):
    async def test_prewarm_publishes_only_under_current_context(self):
        """24c: the startup prewarm publishes nothing under a moved context."""

        for kind in KINDS:
            with self.subTest(kind=kind):
                self.reset_store()
                original = S._health_assembly_fingerprint
                fired: list[int] = []

                def fingerprint(service, *args, **kwargs):
                    result = original(service, *args, **kwargs)
                    if not fired:
                        fired.append(1)
                        rotate(service, kind)
                    return result

                published = self.service._health_cache
                with patch.object(S, "_health_assembly_fingerprint", fingerprint):
                    await self.service.start_historical_validation()
                self.assertEqual(fired, [1])
                self.assertIs(self.service._health_cache, published)
                self.assertIsNone(self.service._health_assembly_memo)
                self.assertEqual(
                    self.service._historical_validation["state"], "failed"
                )

    async def test_prewarm_publishes_under_an_unchanged_context(self):
        published = self.service._health_cache
        await self.service.start_historical_validation()
        self.assertIsNot(self.service._health_cache, published)
        self.assertIsNotNone(self.service._health_assembly_memo)
        self.assertIs(
            self.service._health_cache_context.values,
            self.service.sensitive_values,
        )


class InspectionPathTests(_Lifecycle):
    """H4: the projection rebuild and the stale records view never resolve.

    Each fixture plan targets the same automation, so a new fixture
    supersedes the last; each subTest checks its own due transition, with
    the superseded record filed under another identifier.
    """

    DUE = {
        "plan_expiry": ("due_plan_expiry", "_plan_expiration_applies"),
        "challenge_expiry": ("due_challenge_expiry", "_challenge_has_expired"),
        "terminal_invalidation": (
            "terminal_pending_challenge",
            "_terminal_challenge_requires_invalidation"),
    }

    async def fixtures(self):
        """Yield each due fixture, with a misfiled copy of its record."""

        for fixture, (make, predicate) in self.DUE.items():
            # The fixture supersedes this plan; its record is then filed
            # under another identifier.
            prior = self.repository._path((await self.plan())["plan_id"])
            plan_id = await getattr(self, make)()
            misfiled = prior.with_name(f"{'f' * 32}.json")
            prior.rename(misfiled)
            due = lambda plan_id=plan_id, predicate=predicate: getattr(
                self.service, predicate)(self.repository.get(plan_id))
            yield fixture, due, (misfiled, prior)
            if misfiled.exists():
                misfiled.rename(prior)

    @contextmanager
    def watched(self):
        paths = sorted((self.root / "plans").rglob("*.json"))
        digests = {path: _sha(path) for path in paths}
        calls: list[str] = []
        stack = ExitStack()
        for name in ("_resolve_lifecycle", "_before_lifecycle_write", *TRANSITION_HELPERS):
            original = getattr(S, name)

            def spy(service, *args, _name=name, _original=original, **kwargs):
                calls.append(_name)
                return _original(service, *args, **kwargs)

            stack.enter_context(patch.object(S, name, spy))
        effects = SideEffects(self, self.service)
        with stack:
            yield calls
        effects.stack.close()
        self.assertEqual(calls, [])
        self.assertEqual(effects.mutations(), {})
        self.assertEqual({path: _sha(path) for path in paths}, digests)

    async def test_stale_records_never_resolves_or_persists_lifecycle(self):
        """35b, 35c: on the loop the stale list reads no plan (HAMCP-738
        J-D1a); off it the read-only branch validates every stored plan.
        Neither branch resolves or persists a lifecycle transition."""

        async for fixture, due, _misfiled in self.fixtures():
            for on_loop in (True, False):
                with self.subTest(fixture=fixture, on_loop=on_loop):
                    self.assertTrue(due())
                    self.repository.rebuild_navigation_index()
                    self.assertFalse(self.service._projection_index_current())
                    with self.watched():
                        if on_loop:
                            records = self.service.stuck_governance_records()
                        else:
                            records = await asyncio.to_thread(
                                self.service.stuck_governance_records
                            )
                    self.assertIn("projection_failed_plans", records)
                    self.assertEqual(
                        "projection_failed_plans_status" in records, on_loop
                    )
                    self.assertTrue(due())

    async def test_projection_rebuild_never_resolves_or_persists_lifecycle(self):
        async for fixture, due, (misfiled, prior) in self.fixtures():
            with self.subTest(fixture=fixture):
                self.assertTrue(due())
                with self.watched():
                    self.service._rebuild_projection_failure_index()
                self.assertTrue(self.service._projection_index_current())
                self.repository.rebuild_navigation_index()
                # HAMCP-829: the cooperative pass leaves a misfiled record
                # out as a gap, and still resolves nothing.
                with self.watched():
                    self.assertTrue(await self.service._projection_rebuild_pass())
                self.assertIn(misfiled.stem, self.repository.unlisted_plan_ids())
                misfiled.rename(prior)
                self.repository.rebuild_navigation_index()
                with self.watched():
                    self.assertTrue(await self.service._projection_rebuild_pass())
                self.assertTrue(due())


class CapturedValuesScanTests(_Lifecycle):
    """X3, X4: each projection scan uses its walk's captured values.

    The same property as 24e: every stored plan is checked with the values
    of the context its walk captured, by identity, never the live
    ``sensitive_values``. The live values rotate after the first scan, so a
    scan that read them would see another tuple. A rotated context being
    discarded later does not pin this, so the scans themselves are spied.
    """

    WALKS = {
        "rebuild": "_rebuild_projection_failure_index",
        "pass": "_projection_rebuild_pass",
        "records": "_acknowledgement_health",
    }

    async def asyncSetUp(self):
        await super().asyncSetUp()
        for _ in range(3):
            await self.plan()

    async def run_walk(self, walk: str) -> None:
        self.repository.rebuild_navigation_index()
        if walk == "rebuild":
            self.service._rebuild_projection_failure_index()
        elif walk == "pass":
            await self.service._projection_rebuild_pass()
        else:
            # Off the loop with a stale index: the read-only branch reads
            # and checks every stored plan.
            self.assertFalse(self.service._projection_index_current())
            await asyncio.to_thread(self.service.stuck_governance_records)

    async def assert_scans_use_captured_values(
        self, walk: str, spied: str, caller: str
    ) -> None:
        real_capture = S._capture_validation_context
        real_spied = getattr(S, spied)
        contexts: list = []
        calls: list[tuple] = []

        def capture(service):
            ctx = real_capture(service)
            if sys._getframe(1).f_code.co_name == self.WALKS[walk]:
                contexts.append(ctx)
            return ctx

        def spy(service, plan, *args, **kwargs):
            if contexts and sys._getframe(1).f_code.co_name == caller:
                values = args[0] if args else kwargs.get("values")
                calls.append((values, service.sensitive_values))
                if len(calls) == 1:
                    rotate(service, "values")
            return real_spied(service, plan, *args, **kwargs)

        with patch.object(S, "_capture_validation_context", capture), \
                patch.object(S, spied, spy):
            await self.run_walk(walk)
        self.assertEqual(len(contexts), 1)
        self.assertGreaterEqual(len(calls), 2)
        (ctx,) = contexts
        for values, _live in calls:
            self.assertIs(values, ctx.values)
        # The rotation took: later scans ran while the live values differed.
        self.assertIsNot(calls[-1][1], ctx.values)

    async def test_index_scan_passes_the_captured_values(self):
        """X4: ``_index_projection`` passes ``ctx.values`` on both walks."""

        for walk in ("rebuild", "pass"):
            with self.subTest(walk=walk):
                await self.assert_scans_use_captured_values(
                    walk, "_projection_failure_for_plan",
                    "_projection_failure_or_gap",
                )

    async def test_projection_check_scans_with_the_values_it_is_given(self):
        """X3: ``_projection_failure_for_plan`` hands its ``values`` to the
        safety scan, on the rebuild, the pass and the read-only records."""

        for walk in self.WALKS:
            with self.subTest(walk=walk):
                await self.assert_scans_use_captured_values(
                    walk, "_require_v2_persisted_plan_safe",
                    "_projection_failure_for_plan",
                )

class RecordStampTests(_Lifecycle):
    """761 R1-01: a due record that changes in place after the scan's file
    verification, under an unchanged context, is never overwritten."""

    async def test_a_record_changed_before_the_lifecycle_save_is_preserved(self):
        plan_id = await self.due_plan_expiry()
        path = self.repository._path(plan_id)
        edited: list[bytes] = []
        original_resolve = S._resolve_lifecycle

        def resolve(service, plan, **kwargs):
            # After verify_files and checkpoint (c), before the hook: an
            # in-place rewrite moves only this record's own stamp.
            if plan.plan_id == plan_id and not edited:
                path.write_bytes(path.read_bytes() + b"\n")
                edited.append(path.read_bytes())
            return original_resolve(service, plan, **kwargs)

        ctx = self.service._capture_validation_context()
        with self.hook_spy() as calls:
            effects = SideEffects(self, self.service)
            with patch.object(S, "_resolve_lifecycle", resolve):
                with self.assertRaises(GovernanceError) as raised:
                    await self.service.async_health_summary()
            effects.stack.close()
        self.assert_refused(raised)
        self.assertEqual(len(edited), 1)
        self.assertEqual(calls, [plan_id])
        self.assertEqual(effects.mutations(), {})
        self.assertEqual(path.read_bytes(), edited[0])
        self.assertTrue(self.service._context_current(ctx))
        # The next call scans the record as it now stands and expires it.
        await self.service.async_health_summary()
        self.assertEqual(self.repository.get(plan_id).status, PlanStatus.EXPIRED)


class DetectorInputMemoTests(_Lifecycle):
    """761 R1-02: the terminal projection memo and the actionability memo
    miss when one detector input moves and the record and task bytes do
    not."""

    TERMINAL = 3
    INPUTS = ("values", "path_generation", "set_generation")

    async def terminal_plans(self) -> list[str]:
        plan_ids = []
        for _ in range(self.TERMINAL):
            plan_id = (await self.plan())["plan_id"]
            stored = self.repository.get(plan_id)
            stored.status = PlanStatus.REJECTED
            self.repository.save(stored)
            plan_ids.append(plan_id)
        return plan_ids

    def move(self, name: str) -> None:
        if name == "values":
            # Equal values keep the digest; the detector input must change.
            self.service.sensitive_values = (
                *self.service.sensitive_values, "d1h-synthetic-moved-value")
        else:
            rotate(self.service, name)

    async def health(self) -> tuple[dict, dict, list[str]]:
        evaluated: list[str] = []
        original = S._approval_is_actionable

        def actionable(service, plan, *args, **kwargs):
            evaluated.append(plan.plan_id)
            return original(service, plan, *args, **kwargs)

        with patch.object(S, "_approval_is_actionable", actionable):
            await self.service.async_health_summary()
        return (
            dict(self.service._health_incremental_last_run),
            dict(self.service._health_actionable_run),
            evaluated,
        )

    async def test_a_detector_input_change_misses_both_memos(self):
        terminal = await self.terminal_plans()
        for name in self.INPUTS:
            with self.subTest(input=name):
                self.reset_store()
                await self.service.async_health_summary()
                # Positive control under an unchanged context. A dropped
                # assembly memo forces a rebuilt assembly, so the
                # actionability memo is consulted (a reused one skips it).
                self.service._health_assembly_memo = None
                run, flags, evaluated = await self.health()
                self.assertEqual(run["assembly"], "rebuilt")
                self.assertEqual(run["projection_hits"], self.TERMINAL)
                self.assertEqual(flags["hits"], self.TERMINAL)
                self.assertFalse(set(terminal) & set(evaluated))
                self.move(name)
                run, flags, evaluated = await self.health()
                self.assertEqual(run["assembly"], "rebuilt")
                self.assertEqual(run["projection_hits"], 0)
                self.assertGreaterEqual(run["projection_misses"], self.TERMINAL)
                self.assertEqual(flags["hits"], 0)
                self.assertTrue(set(terminal) <= set(evaluated))


# L2: the warm/cold equivalence oracle (design note section 9). A path names
# its whole subtree. Volatile paths describe how one call ran; every other
# field, persisted history and lifecycle timestamps included, must agree.
VOLATILE_PATHS = frozenset({
    ("plan_store_scaling", "health_cache_hit_count"),
    ("plan_store_scaling", "health_cache_rebuild_count"),
    ("plan_store_scaling", "projection_index_rebuild_count"),
    ("plan_store_scaling", "projection_index_update_count"),
    ("plan_store_scaling", "hot_paths"),  # timings and *_elapsed_ms
    ("plan_store_scaling", "safety_verdict_cache"),
    ("plan_store_scaling", "incremental_health_index"),
    ("plan_store_scaling", "plan_navigation", "full_history_scan_count"),
    ("plan_store_scaling", "plan_navigation", "records_deserialized"),
    ("plan_store_scaling", "task_navigation", "full_history_scan_count"),
    ("plan_store_scaling", "task_navigation", "records_deserialized"),
    ("storage", "navigation", "full_history_scan_count"),
    ("storage", "navigation", "records_deserialized"),
    ("execution_tasks", "rehydration_attempts"),
    ("execution_tasks", "storage", "navigation", "full_history_scan_count"),
    ("execution_tasks", "storage", "navigation", "records_deserialized"),
    ("execution_tasks", "storage", "rehydration_attempts"),
})
COMPARED_PATHS = frozenset({
    *((key,) for key in (
        "active_apply_operations", "approval_authority_version",
        "approval_consumption_count", "approval_notifications",
        "approval_principal_mismatches", "approval_sequence_failures",
        "consumed_elevated_approval_bundles", "consumed_standard_approval_bundles",
        "enabled", "execution_tasks", "expired_challenge_count", "expired_plans",
        "external_approval_enabled", "externally_approved_plans", "f3",
        "failed_apply_count", "granted_approval_count",
        "granted_elevated_acknowledgements",
        "historical_policy_snapshot_compatibility", "historical_validation",
        "ingress_approval_ui_configured", "invalidated_challenge_count",
        "last_approval_failure_category", "last_successful_change_at",
        "manual_review_warning", "operational_administration",
        "pending_challenge_count", "pending_elevated_acknowledgements",
        "pending_plan_approvals", "plans_awaiting_approval",
        "plans_by_policy_class", "plans_requiring_approval",
        "plans_with_pending_external_challenge", "policy_class_accounting_valid",
        "policy_snapshot_mismatches", "prohibited_policy_decisions",
        "projection_failure_category_model", "projection_failure_count",
        "projection_failure_warning", "projection_failures",
        "projection_failures_truncated", "record_acknowledgement",
        "rejected_approval_count", "rejected_plans", "restart_reconciliation",
        "rollback_pending_count", "storage", "storage_corruption_count",
        "storage_status", "total_plans",
    )),
    *(("plan_store_scaling", key) for key in (
        "authorization_source", "derived_state_role", "historical_integrity",
        "plan_navigation", "task_navigation",
    )),
})
V1_FIXTURE = ROOT / "tests" / "fixtures" / "beta6_legacy_prohibited_expired_automation_a.json"


def _leaves(value, path=()):
    if isinstance(value, dict) and value:
        for key, child in value.items():
            yield from _leaves(child, (*path, key))
    else:
        yield path, value


def _under(path, prefixes) -> bool:
    return any(path[:len(prefix)] == prefix for prefix in prefixes)


def oracle_differences(cold: dict, warm: dict) -> list[tuple]:
    """Compared leaves that differ, or exist on one side only."""

    cold_leaves, warm_leaves = dict(_leaves(cold)), dict(_leaves(warm))
    missing = object()
    return sorted(
        path for path in set(cold_leaves) | set(warm_leaves)
        if not _under(path, VOLATILE_PATHS)
        and cold_leaves.get(path, missing) != warm_leaves.get(path, missing)
    )


class EquivalenceOracleTests(_Lifecycle):
    """L2: warm health (171 hits) equals cold health (deep rescan)."""

    async def store(self) -> None:
        created = await self.plan()
        await self.approve(created)
        applied = await self.service.apply(created["plan_id"], created["plan_hash"])
        self.assertEqual(applied["status"], "applied")
        await self.plan()  # a second, still-open v2 plan
        # A contract-v1 record written by the exact shipped beta 6 writer.
        legacy = json.loads(V1_FIXTURE.read_text(encoding="utf-8"))
        (self.root / "plans" / f"{legacy['plan_id']}.json").write_bytes(
            V1_FIXTURE.read_bytes())
        self.reset_store()

    async def cold_and_warm(self) -> tuple[dict, dict]:
        await self.store()
        cold = await self.service.async_health_summary(deep_storage_audit=True)
        warm = await self.service.async_health_summary()
        return cold, warm

    async def test_warm_and_cold_health_agree_under_controlled_clock(self):
        cold, warm = await self.cold_and_warm()
        self.assertEqual(oracle_differences(cold, warm), [])
        # The persisted history timestamp is present, and compared.
        self.assertIsNotNone(warm["last_successful_change_at"])
        self.assertFalse(_under(("last_successful_change_at",), VOLATILE_PATHS))
        # Telemetry, separately: cold is all misses, warm all hits, and the
        # v1 record is not_applicable to the detector in both runs.
        runs = {
            name: summary["plan_store_scaling"]["safety_verdict_cache"]["last_run"]
            for name, summary in (("cold", cold), ("warm", warm))
        }
        eligible = runs["cold"]["misses"]
        self.assertGreaterEqual(eligible, 2)
        self.assertEqual(runs["cold"]["mode"], "deep_rescan")
        self.assertEqual(runs["cold"]["hits"], 0)
        self.assertEqual(runs["warm"]["mode"], "cached")
        self.assertEqual(runs["warm"]["hits"], eligible)
        self.assertEqual(runs["warm"]["misses"], 0)
        for name, run in runs.items():
            self.assertEqual(run["not_applicable"], 1, name)

    async def test_equivalence_oracle_fails_on_one_persisted_timestamp(self):
        cold, warm = await self.cold_and_warm()
        changed = deepcopy(warm)
        changed["last_successful_change_at"] = (
            self.clock.value + timedelta(seconds=1)).isoformat()
        self.assertEqual(
            oracle_differences(cold, changed), [("last_successful_change_at",)])
        # A volatile counter alone never fails it.
        changed = deepcopy(warm)
        changed["plan_store_scaling"]["health_cache_hit_count"] += 7
        self.assertEqual(oracle_differences(cold, changed), [])

    async def test_every_health_field_is_volatile_or_compared(self):
        cold, warm = await self.cold_and_warm()
        for summary in (cold, warm):
            unknown = sorted(
                path for path, _ in _leaves(summary)
                if not _under(path, VOLATILE_PATHS)
                and not _under(path, COMPARED_PATHS)
            )
            self.assertEqual(unknown, [], "classify new health fields")
        self.assertFalse(VOLATILE_PATHS & COMPARED_PATHS)


class OverlayIdentifierTests(Hamcp253IngressCase):
    """31: a value configured during the overlay never leaves as a row.

    Adapts tests/test_hamcp253_round2_corrections.py:182-204. The record is
    stored consistently under a synthetic identifier that is NOT configured
    when the scan builds its rows; the rotation configures it while the
    overlay runs. Only the overlay context check withholds those rows.
    """

    IDENTIFIER = "d768" * 8

    # The 253 output collector and row assertion, reused unchanged.
    outputs = round2.HealthIdentificationScreensConfiguredValuesTests.outputs
    assert_listed = round2.HealthIdentificationScreensConfiguredValuesTests.assert_listed

    async def test_rotation_during_overlay_withholds_identifier(self):
        damaged, normal = await self.projection_failed_plans(count=2)
        old_path = self.repository._path(damaged)
        rewrite_json(old_path, lambda data: data.update(plan_id=self.IDENTIFIER))
        old_path.rename(self.repository._path(self.IDENTIFIER))
        self.restart()
        # Unconfigured, the identifier is an ordinary listed row.
        self.assert_listed(
            await self.service.async_health_summary(),
            {self.IDENTIFIER: self.IDENTIFIER, normal: normal},
        )
        original = S._apply_acknowledgement_health
        # Sync health has no later check, so only its subTest kills mutant 31;
        # async health also refuses at checkpoint (f) (mutant 29-f).
        consumers = {
            "sync": lambda: _awaitable(self.service.health_summary()),
            "async": lambda: self.service.async_health_summary(),
        }
        for consumer, call in consumers.items():
            with self.subTest(consumer=consumer):
                self.restart()  # the configured values again exclude it
                fired: list[int] = []

                def acknowledgement(service, summary, fired=fired):
                    result = original(service, summary)
                    if not fired:
                        fired.append(1)
                        service.sensitive_values = (
                            *service.sensitive_values, self.IDENTIFIER)
                    return result

                with patch.object(S, "_apply_acknowledgement_health", acknowledgement):
                    with self.assertRaises(GovernanceError) as raised:
                        await call()
                self.assertEqual(fired, [1])
                self.assertEqual(
                    raised.exception.code, ErrorCode.CHANGE_PLAN_STORAGE_ERROR)
                self.assertEqual(raised.exception.details, SUPERSEDED)
                refusal = repr(raised.exception) + json.dumps(raised.exception.details)
                self.assertNotIn(self.IDENTIFIER, refusal)
                self.assertIsNone(self.service._health_cache_key)
                # Every later output runs under the new context and screens it.
                with round2.no_home_assistant(self):
                    outputs = await self.outputs([normal])
                for where, text in outputs.items():
                    self.assertNotIn(self.IDENTIFIER, text, where)
                for where in ("health", "ingress /records"):
                    self.assertIn(normal, outputs[where], where)
                self.assert_listed(
                    json.loads(outputs["health"]),
                    {self.IDENTIFIER: UNRECOGNIZED, normal: normal},
                )
                mcp_health = json.loads(outputs["mcp get_server_health"])
                self.assertIs(mcp_health["success"], True)
                self.assert_listed(
                    mcp_health["data"]["governance"],
                    {self.IDENTIFIER: UNRECOGNIZED, normal: normal},
                )


async def _awaitable(value):
    return value


class _ListStore(unittest.IsolatedAsyncioTestCase):
    PLANS = 3
    VALUES = ("d1h-synthetic-value-one", "d1h-synthetic-value-two")

    async def asyncSetUp(self) -> None:
        self.clock = _freeze_clock(self)
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name) / "plans"
        _write_terminal_history(self.root, self.PLANS)
        self.addCleanup(secret_paths.reset)
        self.addCleanup(secret_set.reset)
        self.service = self.make_service()

    def make_service(self) -> ChangeGovernanceService:
        service = ChangeGovernanceService(
            ChangePlanRepository(self.root),
            FakeGateway({"synthetic_automation": CURRENT}),
            now=Clock(),
            sensitive_values=self.VALUES,
        )
        self.addAsyncCleanup(service.aclose_projection_rebuild)
        return service

    @contextmanager
    def captures(self):
        calls: list[int] = []
        original = S._capture_validation_context

        def capture(service):
            # The page walk's captures only; a background projection pass
            # started by a stale index captures its own.
            if sys._getframe(1).f_code.co_name == "_plan_page_walk":
                calls.append(1)
            return original(service)

        with patch.object(S, "_capture_validation_context", capture):
            yield calls

    @contextmanager
    def rotating_fill(self, kind: str, times: int):
        """Rotate inside ``fill_page``: after the walk's last per-row check
        and before its final one."""

        fired: list[int] = []
        original = paging.fill_page

        def fill(*args, **kwargs):
            page = original(*args, **kwargs)
            if len(fired) < times:
                fired.append(1)
                rotate(self.service, kind)
            return page

        with patch.object(service_module.paging, "fill_page", fill):
            yield fired


class ListContextTests(_ListStore):
    def exits(self) -> dict[str, dict]:
        # The walk stops on size once the rows kept reach the budget: two
        # rows of three.
        row = self.service.list_plans("", 1)["plans"][0]
        size = len(json.dumps(row, separators=(",", ":"), default=str))
        return {
            "limit": {"limit": 2},
            "end_of_candidates": {"limit": 20},
            "size_budget": {"limit": 20, "page_budget_chars": 2 * size},
        }

    async def _assert_restart_then_refusal(self, call) -> None:
        for kind in KINDS:
            for exit_name, arguments in self.exits().items():
                with self.subTest(kind=kind, exit=exit_name, rotations=1):
                    self.service = self.make_service()
                    expected = await call(**arguments)
                    with self.captures() as captures, \
                            self.rotating_fill(kind, 1) as fired:
                        page = await call(**arguments)
                    self.assertEqual(fired, [1])
                    self.assertEqual(len(captures), 2)
                    self.assertEqual(page["plans"], expected["plans"])
                with self.subTest(kind=kind, exit=exit_name, rotations=2):
                    with self.captures() as captures, \
                            self.rotating_fill(kind, 2) as fired:
                        with self.assertRaises(GovernanceError) as raised:
                            await call(**arguments)
                    self.assertEqual(fired, [1, 1])
                    self.assertEqual(len(captures), 2)
                    self.assertEqual(raised.exception.details, SUPERSEDED)

    async def test_sync_list_rotation_before_budget_return_discards_page(self):
        """H1b, H1d: the final check is the sync walk's only context check."""

        async def call(**arguments):
            return self.service.list_plans("", **arguments)

        await self._assert_restart_then_refusal(call)

    async def test_async_list_rotation_on_last_row_discards_page(self):
        """H1c: after the last per-row yield check, before the return."""

        async def call(**arguments):
            return await self.service.async_list_plans("", **arguments)

        await self._assert_restart_then_refusal(call)

    async def test_sync_list_deadline_exit_passes_the_final_check(self):
        for kind in KINDS:
            with self.subTest(kind=kind):
                self.service = self.make_service()
                self.service._plan_list_time_budget = 0
                with self.captures() as captures, \
                        self.rotating_fill(kind, 1) as fired:
                    page = self.service.list_plans("", 20)
                self.assertEqual(fired, [1])
                self.assertEqual(len(captures), 2)
                self.assertEqual(page["page_limit_reason"], "time_limit")

    async def test_list_row_screen_uses_the_captured_values(self):
        """24e: the failure rows are screened with the page's captured
        values, never the live ones, even after a rotation mid-screen."""

        code = sorted(
            service_module.PLAN_PROJECTION_FAILURE_CODES, key=lambda c: c.value
        )[0]
        real_screen = service_module.record_inspection.screened_record_id
        real_capture = S._capture_validation_context

        async def sync_call():
            return self.service.list_plans("", 20)

        async def async_call():
            return await self.service.async_list_plans("", 20)

        for walk, call in (("sync", sync_call), ("async", async_call)):
            with self.subTest(walk=walk):
                self.service = self.make_service()
                self.service._projection_failure_index = {
                    "a" * 32: code, "b" * 32: code,
                }
                contexts: list = []
                screens: list[tuple] = []

                def capture(service):
                    ctx = real_capture(service)
                    if sys._getframe(1).f_code.co_name == "_plan_page_walk":
                        contexts.append(ctx)
                    return ctx

                def screen(plan_id, values):
                    ctx = contexts[-1]
                    if not any(seen is ctx for seen, _ in screens):
                        # Each walk's first row: rotate before its second.
                        rotate(self.service, "values")
                    screens.append((ctx, values))
                    return real_screen(plan_id, values)

                with patch.object(S, "_capture_validation_context", capture), \
                        patch.object(
                            service_module.record_inspection,
                            "screened_record_id", screen,
                        ):
                    with self.assertRaises(GovernanceError) as raised:
                        await call()
                self.assertEqual(len(contexts), 2)
                self.assertEqual(len(screens), 4)
                for ctx, values in screens:
                    self.assertIs(values, ctx.values)
                # Second: each walk's final check sees the move; the restart
                # moves again, so the page is refused, never returned.
                self.assertEqual(raised.exception.details, SUPERSEDED)

    @contextmanager
    def walk_events(self):
        """Each walk's capture, in order with the events a test records."""

        events: list[str] = []
        original = S._capture_validation_context

        def capture(service):
            if sys._getframe(1).f_code.co_name == "_plan_page_walk":
                events.append("capture")
            return original(service)

        with patch.object(S, "_capture_validation_context", capture):
            yield events

    async def test_rotation_at_the_second_in_row_yield_stops_the_row(self):
        """H1e: after the summary's stored-record check and its yield, the
        context is checked before the rest of the row is built."""

        original_check = S._require_v2_persisted_plan_safe
        original_rest = S._is_effectively_prohibited_plan

        async def sync_call():
            return self.service.list_plans("", 20)

        async def async_call():
            return await self.service.async_list_plans("", 20)

        for kind in KINDS:
            for walk, call in (("sync", sync_call), ("async", async_call)):
                with self.subTest(kind=kind, walk=walk):
                    self.service = self.make_service()
                    expected = await call()
                    with self.walk_events() as events:

                        def check(service, plan, *args):
                            original_check(service, plan, *args)
                            caller = sys._getframe(1).f_code.co_name
                            if caller == "_public_steps" and "rotate" not in events:
                                events.append("rotate")
                                rotate(service, kind)

                        def rest(service, plan):
                            if sys._getframe(1).f_code.co_name == "_public_steps":
                                events.append("rest")
                            return original_rest(service, plan)

                        with patch.object(
                            S, "_require_v2_persisted_plan_safe", check
                        ), patch.object(
                            S, "_is_effectively_prohibited_plan", rest
                        ):
                            page = await call()
                    rotated = events.index("rotate")
                    self.assertEqual(events[:rotated], ["capture"])
                    # The row stops at the check: the walk restarts.
                    self.assertEqual(events[rotated + 1], "capture")
                    self.assertEqual(events.count("capture"), 2)
                    self.assertEqual(page["plans"], expected["plans"])

    async def test_rotation_at_the_last_between_row_yield_skips_the_recheck(self):
        """H1f: the between-row check runs before ``_recheck_plan_page``, so
        the recheck never runs after a move."""

        original_recheck = S._recheck_plan_page
        original_rest = S._is_effectively_prohibited_plan
        for kind in KINDS:
            with self.subTest(kind=kind):
                self.service = self.make_service()
                expected = await self.service.async_list_plans("", 20)
                rows: list[str] = []
                with self.walk_events() as events:

                    def rest(service, plan):
                        # The last row, after its last in-row yield and
                        # check: the next yield is the last between rows.
                        if sys._getframe(1).f_code.co_name == "_public_steps":
                            rows.append(plan.plan_id)
                            if len(rows) == self.PLANS:
                                events.append("rotate")
                                rotate(service, kind)
                        return original_rest(service, plan)

                    def recheck(service, *args, **kwargs):
                        events.append("recheck")
                        return original_recheck(service, *args, **kwargs)

                    with patch.object(
                        S, "_is_effectively_prohibited_plan", rest
                    ), patch.object(S, "_recheck_plan_page", recheck):
                        page = await self.service.async_list_plans("", 20)
                self.assertEqual(
                    events, ["capture", "rotate", "capture", "recheck"]
                )
                self.assertEqual(page["plans"], expected["plans"])

    async def test_async_list_rotation_between_rows_restarts_the_page(self):
        """The per-row yield check: rows from the old context are dropped."""

        for kind in KINDS:
            with self.subTest(kind=kind):
                self.service = self.make_service()
                expected = await self.service.async_list_plans("", 20)
                summaries: list[str] = []
                original = S._plan_list_summary

                def summary(service, plan, failures):
                    summaries.append(plan.plan_id)
                    if len(summaries) == 2:
                        rotate(service, kind)
                    return original(service, plan, failures)

                with self.captures() as captures, \
                        patch.object(S, "_plan_list_summary", summary):
                    page = await self.service.async_list_plans("", 20)
                self.assertEqual(len(captures), 2)
                self.assertEqual(len(summaries), 2 + self.PLANS)
                self.assertEqual(page["plans"], expected["plans"])


class ProjectionCurrencyTests(_ListStore):
    """M6 and 24f: one predicate, navigation and rebuild count and context."""

    def stale_by(self, cause: str) -> None:
        service = self.service
        if cause == "navigation":
            payload_path = sorted(self.root.glob("*.json"))[0]
            target = self.root / f"{'e' * 32}.json"
            data = json.loads(payload_path.read_text(encoding="utf-8"))
            data["plan_id"] = "e" * 32
            target.write_text(json.dumps(data), encoding="utf-8")
            state = self.root.stat()
            later = state.st_mtime_ns + 1_000_000_000
            import os
            os.utime(self.root, ns=(later, later))
        elif cause == "rebuild_count":
            service.repository.index_rebuild_count += 1
        else:
            rotate(service, cause)

    CAUSES = ("navigation", "rebuild_count", *KINDS)

    async def test_projection_currency_needs_navigation_rebuild_count_and_context(self):
        consumers = {
            "status": self._status,
            "ensure": self._ensure,
            "acknowledgement": self._acknowledgement,
            "job": self._job,
            "page": self._page,
        }
        for consumer, check in consumers.items():
            for cause in self.CAUSES:
                with self.subTest(consumer=consumer, cause=cause):
                    self.service = self.make_service()
                    self.service.list_plans("", 5)
                    self.assertTrue(self.service._projection_index_current())
                    self.stale_by(cause)
                    await check()

    async def _status(self):
        self.assertIs(self.service.projection_index_status()["current"], False)

    async def _ensure(self):
        calls: list[int] = []
        original = S._rebuild_projection_failure_index

        def rebuild(service, **kwargs):
            calls.append(1)
            return original(service, **kwargs)

        with patch.object(S, "_rebuild_projection_failure_index", rebuild):
            self.service._ensure_projection_index_current()
        self.assertEqual(calls, [1])

    async def _acknowledgement(self):
        calls: list[int] = []
        original = self.service.repository.read_all_for_inspection

        def read(*args, **kwargs):
            calls.append(1)
            return original(*args, **kwargs)

        with patch.object(self.service.repository, "read_all_for_inspection", read):
            # On the loop the stuck list stays unlisted (HAMCP-738 J-D1a):
            # stale by the same predicate, it never reads every plan there.
            # 24f6: for a context cause the rebuild count has not moved, so
            # a count-only stuck predicate would read every plan here.
            on_loop = self.service.stuck_governance_records()
            self.assertEqual(calls, [])
            self.assertEqual(on_loop["projection_failed_plans_status"], "stale")
            off_loop = await asyncio.to_thread(
                self.service.stuck_governance_records
            )
        self.assertEqual(calls, [1])
        self.assertNotIn("projection_failed_plans_status", off_loop)

    async def _job(self):
        passes = self.service._projection_rebuild_passes
        self.service._start_projection_rebuild()
        job = self.service.projection_rebuild_job()
        self.assertIsNotNone(job)
        await job
        self.assertEqual(self.service._projection_rebuild_passes, passes + 1)
        self.assertTrue(self.service._projection_index_current())

    async def _page(self):
        # 24f5: the walk knows at its start that it serves a stale index, so
        # every row is resolved as rebuilding (G14), not only the page after
        # D1a's recheck.
        flags: list[bool] = []
        original = S._plan_list_candidate

        def candidate(service, *args, **kwargs):
            flags.append(kwargs["rebuilding"])
            return original(service, *args, **kwargs)

        with patch.object(S, "_plan_list_candidate", candidate):
            page = await self.service.async_list_plans("", 5)
        self.assertEqual(page["projection_index"]["status"], "rebuilding")
        self.assertIs(page["partial"], True)
        self.assertTrue(flags)
        self.assertTrue(all(flags), flags)

    async def test_records_decide_currency_once_per_call(self):
        """761 R1-03: the index goes stale between the stuck list's check and
        the records read; the loop still never reads every stored plan."""

        for cause in self.CAUSES:
            with self.subTest(cause=cause):
                self.service = self.make_service()
                self.service.list_plans("", 5)
                self.assertTrue(self.service._projection_index_current())
                fired: list[int] = []
                reads: list[int] = []
                original_current = S._projection_index_current
                original_read = self.service.repository.read_all_for_inspection

                def current(service):
                    result = original_current(service)
                    if not fired:
                        fired.append(1)
                        self.stale_by(cause)
                    return result

                def read(*args, **kwargs):
                    reads.append(1)
                    return original_read(*args, **kwargs)

                with patch.object(S, "_projection_index_current", current), \
                        patch.object(
                            self.service.repository, "read_all_for_inspection",
                            read):
                    records = self.service.stuck_governance_records()
                self.assertEqual(fired, [1])
                self.assertFalse(self.service._projection_index_current())
                self.assertEqual(reads, [])
                self.assertNotIn("projection_failed_plans_status", records)

    async def test_a_secret_path_change_mid_pass_discards_the_pass(self):
        """G6c: the rebuild pass checks both generations as well as values."""

        original = S._index_projection
        for reconfigure in (secret_paths.reset, secret_set.reset):
            with self.subTest(reconfigure=reconfigure.__module__):
                fired: list[int] = []

                def index(service, *args, **kwargs):
                    if not fired:
                        fired.append(1)
                        reconfigure()
                    return original(service, *args, **kwargs)

                self.service.repository.rebuild_navigation_index()
                with patch.object(S, "_index_projection", index):
                    self.assertFalse(
                        await self.service._projection_rebuild_pass()
                    )
                    self.assertFalse(self.service._projection_index_current())
                    self.assertTrue(
                        await self.service._projection_rebuild_pass()
                    )
                self.assertTrue(self.service._projection_index_current())


# --- Static pins -----------------------------------------------------------


def _tree(path: Path = SERVICE_SOURCE) -> ast.Module:
    return ast.parse(path.read_text(encoding="utf-8"))


def _service_methods() -> dict[str, ast.FunctionDef | ast.AsyncFunctionDef]:
    for node in ast.walk(_tree()):
        if isinstance(node, ast.ClassDef) and node.name == "ChangeGovernanceService":
            return {
                item.name: item for item in node.body
                if isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef))
            }
    raise AssertionError("ChangeGovernanceService not found")


def _calls(node: ast.AST) -> list[ast.Call]:
    return [item for item in ast.walk(node) if isinstance(item, ast.Call)]


def _called_name(call: ast.Call) -> str | None:
    func = call.func
    if isinstance(func, ast.Attribute):
        return func.attr
    if isinstance(func, ast.Name):
        return func.id
    return None


def _self_calls(node: ast.AST) -> set[str]:
    return {
        call.func.attr for call in _calls(node)
        if isinstance(call.func, ast.Attribute)
        and isinstance(call.func.value, ast.Name)
        and call.func.value.id == "self"
    }


class StaticPinTests(unittest.TestCase):
    CAPTURE_SITES = {
        "_rebuild_projection_failure_index": 1,
        "_projection_rebuild_pass": 1,
        "_plan_page_walk": 1,
        "_acknowledgement_health": 1,
        "_async_health_scan": 1,
        "_build_health_summary": 1,
    }

    def test_capture_points_are_pinned(self):
        """29c1-29c4: no consumer re-captures; a new capture site fails."""

        sites: dict[str, int] = {}
        for name, method in _service_methods().items():
            count = sum(
                1 for call in _calls(method)
                if _called_name(call) == "_capture_validation_context"
            )
            if count:
                sites[name] = count
        self.assertEqual(sites, self.CAPTURE_SITES)

    # Every caller of the lifecycle resolver or a transition helper. Each is
    # (i) a fresh load resolved with no ``await`` before it in the method, so
    # nothing reconfigures between load and write, or (h) a site that passes
    # the D1h hook. A new site fails until it is classified here.
    LIFECYCLE_SITES = {
        "_resolve_task_for_apply": "i",
        "_supersede_prior": "i",
        "get_plan": "i",
        "approve": "i",
        "issue_external_csrf": "i",
        "decide_external_approval": "i",
        "_apply_operational_lifecycle": "i",
        "_apply_operational_backup": "i",
        "_apply_configuration_plan": "i",
        "_apply_locked": "i",
        "rollback_change": "i",
        "_resolved_plans_with_projection_failures": "h",
        "_resolved_plan_ids": "h",
        "_async_health_scan": "h",
        "_resolve_lifecycle": "helper",
    }

    def test_lifecycle_call_sites_are_classified(self):
        names = {"_resolve_lifecycle", *TRANSITION_HELPERS}
        methods = _service_methods()
        sites: dict[str, list[ast.Call]] = {}
        for name, method in methods.items():
            for call in _calls(method):
                if _called_name(call) in names:
                    sites.setdefault(name, []).append(call)
        self.assertEqual(set(sites), set(self.LIFECYCLE_SITES))
        for name, calls in sites.items():
            kind = self.LIFECYCLE_SITES[name]
            for call in calls:
                if kind in {"h", "helper"}:
                    self.assertIn(
                        "before_persist", {kw.arg for kw in call.keywords},
                        f"{name} must pass the lifecycle hook",
                    )
                    continue
                # An ``await`` that is a ``return``'s value leaves the method,
                # so it never precedes the resolve on one path.
                returned = {
                    id(node.value) for node in ast.walk(methods[name])
                    if isinstance(node, ast.Return)
                }
                awaits_before = [
                    node.lineno for node in ast.walk(methods[name])
                    if isinstance(node, ast.Await)
                    and node.lineno < call.lineno
                    and id(node) not in returned
                ]
                self.assertEqual(awaits_before, [], name)

    INSPECTION_ROOTS = (
        "_projection_rebuild_pass",
        "_rebuild_projection_failure_index",
        "_index_projection",
        "_projection_failure_for_plan",
        "stuck_governance_records",
    )
    FORBIDDEN = {
        "_resolve_lifecycle", "_record", "_save", "save",
        "_before_lifecycle_write", *TRANSITION_HELPERS, *APPLY_HELPERS,
    }

    def _reachable(self, roots, methods, skip=()) -> dict[str, set[str]]:
        """Service methods reachable through ``self.`` calls, with the
        forbidden names each one calls."""

        seen: dict[str, set[str]] = {}
        pending = list(roots)
        while pending:
            name = pending.pop()
            if name in seen or name not in methods or name in skip:
                continue
            body = methods[name]
            seen[name] = {
                _called_name(call) for call in _calls(body)
            } & self.FORBIDDEN
            pending.extend(_self_calls(body))
        return seen

    def test_inspection_paths_have_no_lifecycle_reachability(self):
        """H4 (35a, 35b): no path from the inspection consumers to a write."""

        methods = _service_methods()
        reachable = self._reachable(self.INSPECTION_ROOTS, methods)
        # The read-only branch of _acknowledgement_health: the method minus
        # its ``if not storage_read_only`` arm.
        acknowledgement = deepcopy(methods["_acknowledgement_health"])
        for node in ast.walk(acknowledgement):
            if (
                isinstance(node, ast.If)
                and isinstance(node.test, ast.UnaryOp)
                and isinstance(node.test.operand, ast.Name)
                and node.test.operand.id == "storage_read_only"
            ):
                node.body = [ast.Pass()]
        reachable.update(self._reachable(
            ["_acknowledgement_health"],
            {**methods, "_acknowledgement_health": acknowledgement},
        ))
        offending = {name: calls for name, calls in reachable.items() if calls}
        self.assertEqual(offending, {})
        self.assertIn("_projection_failure_for_plan", reachable)
        self.assertIn("_index_projection", reachable)

    def test_plan_page_walk_has_a_single_return_after_the_final_check(self):
        """H1b/H1c: every exit of the walk passes one last context check."""

        walk = _service_methods()["_plan_page_walk"]
        returns = [node for node in ast.walk(walk) if isinstance(node, ast.Return)]
        self.assertEqual(len(returns), 1)
        self.assertIs(walk.body[-1], returns[0])
        final = walk.body[-2]
        self.assertIsInstance(final, ast.Expr)
        self.assertEqual(ast.unparse(final), "self._require_context(ctx)")

    def test_hook_checks_the_context_before_and_after_the_scan(self):
        hook = _service_methods()["_before_lifecycle_write"]
        statements = [ast.unparse(node) for node in hook.body
                      if not isinstance(node, ast.Expr)
                      or not isinstance(node.value, ast.Constant)]
        self.assertEqual(statements, [
            "self._safety_verdict_cache.pop(plan.plan_id, None)",
            "self._require_context(ctx)",
            "if stamp_check is not None:\n    stamp_check()",
            "self._require_v2_persisted_plan_safe(plan, ctx.values)",
            "self._require_context(ctx)",
        ])

    # Condition 1: every reconfiguration entry point, pinned with the
    # function that runs it. Each runs on the event-loop thread at startup.
    RECONFIGURATION_SITES = {
        ("application.py", "create_application"),
        ("application.py", "main"),
        ("application.py", "configure_secret_set"),
    }
    # run_bulk: the bounded bulk pool (HAMCP-801/804).
    OFF_LOOP = {"to_thread", "run_in_executor", "run_bulk", "Thread", "submit", "start_new_thread"}

    def test_reconfiguration_never_runs_off_the_loop_thread(self):
        sites: set[tuple[str, str]] = set()
        off_loop_targets: set[str] = set()
        for path in sorted(PACKAGE.rglob("*.py")):
            tree = _tree(path)
            for function in ast.walk(tree):
                if not isinstance(function, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    continue
                for call in _calls(function):
                    func = call.func
                    if (
                        isinstance(func, ast.Attribute)
                        and func.attr in {"configure", "reset"}
                        and isinstance(func.value, ast.Name)
                        and func.value.id in {"secret_paths", "secret_set"}
                    ):
                        sites.add((str(path.relative_to(PACKAGE)), function.name))
            for call in _calls(tree):
                if _called_name(call) in self.OFF_LOOP:
                    for argument in [*call.args, *(kw.value for kw in call.keywords)]:
                        for node in ast.walk(argument):
                            if isinstance(node, ast.Attribute):
                                off_loop_targets.add(node.attr)
                            elif isinstance(node, ast.Name):
                                off_loop_targets.add(node.id)
        self.assertEqual(sites, self.RECONFIGURATION_SITES)
        reconfigurers = {name for _path, name in sites} | {
            "configure", "reset", "secret_paths", "secret_set",
            "sensitive_values",
        }
        self.assertEqual(off_loop_targets & reconfigurers, set())
        # Each module defines reset() over configure(); neither is
        # reachable from a thread target elsewhere.
        for module in (secret_paths, secret_set):
            with self.subTest(module=module.__name__):
                configure = inspect.getsource(module.configure)
                self.assertIn("with _LOCK:", configure)


def tearDownModule() -> None:
    # The known-secret set is process-wide (HAMCP-726); this module rotates it.
    secret_paths.reset()
    secret_set.reset()


if __name__ == "__main__":
    unittest.main()
