"""HAMCP-797 (R2): work that waits for Core is public before it waits.

R1 publishes a stored intent at the start of every pass
(``test_hamcp797_intent_projection``). R2 adds the wait inside a Core restart
window. These tests show both together: the attempt is public, the child
waits, and one readback settles it once Core is back.
"""

from __future__ import annotations

from datetime import timedelta
import unittest
from unittest.mock import patch

from tests import test_hamcp742_apply_during_recovery as window
from tests import test_hamcp797_intent_projection as projection
from tests import test_hamcp797_window_limits as limits
from tests import test_hamcp797_window_recovery as recovery
from tests.support.core_signed_reference_required import signed_reference_required


@signed_reference_required
class WindowIntentTests(projection._ProductionSweep):
    async def in_window(self, stop, *, lease_live, killed=True):
        authority = await self.use_signed_core()
        created, declaration = await stop()
        if not lease_live:
            self.clock[0] += timedelta(minutes=5)
        self.open_window(authority)
        if killed:
            self.reopen()
        return authority, created, declaration

    async def case(self, stop, expected, *, lease_live, killed=True):
        authority, _created, declaration = await self.in_window(
            stop, lease_live=lease_live, killed=killed
        )
        await self.sweep(trigger="startup")
        self.assert_published(declaration, response=False)
        self.assertFalse(self.record(declaration).terminal)
        for _ in range(2):
            self.clock[0] += timedelta(seconds=30)
            await self.sweep()
            self.assert_published(declaration, response=False)
        await self.restore(authority)
        await self.settles(declaration, expected)

    async def test_stop_at_the_intent(self):
        await self.case(self.stop_after_intent, "verification_mismatch", lease_live=False)
        self.assertEqual([], self.ws.writes())

    async def test_stop_at_the_send(self):
        await self.case(self.stop_after_send, "succeeded_verified", lease_live=False)
        self.assertEqual(1, len(self.ws.writes()))

    async def test_stop_at_the_intent_with_a_live_claim(self):
        await self.case(self.stop_after_intent, "verification_mismatch", lease_live=True)

    async def test_a_cancelled_apply(self):
        await self.case(
            self.stop_after_intent, "verification_mismatch", lease_live=False, killed=False
        )

    async def unpublished_stop(self, entity_id=window.PORCH):
        """The process also stops before the attempt becomes public."""

        with patch.object(self.runtime, "_publish_task_intents", lambda *_a, **_k: None):
            return await self.stop_after_intent(entity_id)

    async def test_a_refused_reapply_publishes_first(self):
        _authority, created, declaration = await self.in_window(
            self.unpublished_stop, lease_live=False, killed=False
        )
        self.assertEqual([], list(self.parent(declaration).provider_attempts))
        with self.assertRaises(window.GovernanceError):
            await self.apply(created)
        self.assert_published(declaration, response=False)

    async def test_a_refused_admin_rerun_publishes_first(self):
        for action in ("rerun_observation", "rerun_verification"):
            with self.subTest(action=action):
                entity_id = f"light.made_up_{action}"
                _created, declaration = await self.unpublished_stop(entity_id)
                self.assertEqual([], list(self.parent(declaration).provider_attempts))
                runtime = self.runtime.children.runtime(declaration["child_id"])
                with (
                    limits.forced_window(),
                    self.assertRaises(window.GovernanceError) as refused,
                ):
                    await self.runtime.reconcile_child(
                        child_id=declaration["child_id"],
                        action=action,
                        record_generation=runtime["record_generation"],
                        prepared_hash=declaration["prepared_operation_hash"],
                        hold_generation_binding="",
                        authorized_principal=recovery.ADMIN,
                    )
                self.assertIs(refused.exception.retryable, True)
                self.assert_published(declaration, response=False)


if __name__ == "__main__":
    unittest.main()
