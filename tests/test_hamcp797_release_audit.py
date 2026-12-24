"""HAMCP-797 fixture: a held reload, and a stop at each durable step of its release.

It holds no test of its own.
"""

from __future__ import annotations

import json
from pathlib import Path
import unittest
from unittest.mock import patch

from tests import test_hamcp271_stranded_children as stranded
from tests import test_hamcp797_terminal_parent_holds as holds
from tests import test_hamcp797_unpromoted_hold as unpromoted


ADMIN = "verified_resolution"
TIMED = "unconfirmed_24h_release"
EVENT = "f3_conflict_hold_release_recorded"


class _Releases(unpromoted._Unpromoted):
    release = holds._Holds.release

    async def held(self):
        """A reload in manual review with its real hold, before 24 hours."""

        _plan, _task, declaration = await self.started(self.reload)
        self.clock.advance(seconds=1900)
        await self.sweeps(2)
        self.assertEqual([(unpromoted.KEY, True)], self.rows())
        return declaration

    def readback_verifies(self):
        """The administrator's own read finds the reload took effect."""

        async def verified(_target):
            return {
                "status": "verified",
                "mismatch_fields": [],
                "evidence": {"reload_effect_observed": True},
            }

        self.lifecycle.verify_reload = verified

    def recorded(self):
        path = Path(self.service.audit.path)
        lines = path.read_text(encoding="utf-8").splitlines() if path.exists() else []
        return [
            (item["evidence_references"]["reason_code"], item["audit_event_id"])
            for item in map(json.loads, lines)
            if item.get("event") == EVENT
        ]

    def reasons(self):
        return [reason for reason, _identity in self.recorded()]

    def refusing(self):
        return patch.object(
            self.service.audit, "write_batch", lambda entries, **_kwargs: 0
        )

    async def restart_with_a_refusing_audit(self):
        with self.refusing():
            self.restart()
            await self.runtime.recover_once("startup")
            await self.sweeps(2)
        return self.reasons()

    def stop_at(self, point):
        """Stop the process before or after one durable step of a release."""

        children, locks = self.runtime.children, self.runtime.locks
        write, drop = children.update_runtime, locks.release_conflict_hold

        def update(child_id, *, changes):
            authority = changes.get("hold_release_authority", self)
            step = (
                None if authority is self
                else "clear" if authority is None else "authority"
            )
            if step and point == ("before", step):
                raise stranded._Crash()
            result = write(child_id, changes=changes)
            if step and point == ("after", step):
                raise stranded._Crash()
            return result

        def released(**kwargs):
            if point == ("before", "lock"):
                raise stranded._Crash()
            result = drop(**kwargs)
            if point == ("after", "lock"):
                raise stranded._Crash()
            return result

        return (
            patch.object(children, "update_runtime", update),
            patch.object(locks, "release_conflict_hold", released),
        )

    async def stopped(self, point, action):
        first, second = self.stop_at(point)
        with first, second, self.assertRaises(stranded._Crash):
            await action()

    async def timed(self):
        await self.sweeps(1)

    def assert_finished(self, declaration, reason):
        self.assertEqual([], self.rows())
        self.assertEqual([], self.tokens(declaration))
        self.assertEqual({reason}, set(self.reasons()))
        self.assertEqual(1, len({identity for _r, identity in self.recorded()}))
        self.assertEqual("manual_review_required", self.child(declaration).normalized_outcome)


if __name__ == "__main__":
    unittest.main()
