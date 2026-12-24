"""HAMCP-797 (R814-C04): a refused terminal entry is still delivered later.

The child ends before the send and leaves no lock, no cancel event and no token
binding event. The audit took the earlier history and refused only the terminal
entry. Nothing else about the child is unfinished, so only the entry itself can
keep it on the list of work. Delivering it must not send, and must not change
the parent.
"""

from __future__ import annotations

from contextlib import contextmanager
import json
from pathlib import Path
import unittest
from unittest.mock import patch

from tests import test_hamcp797_unpromoted_hold as unpromoted

from ha_mcp_engineering.f3.executor import SharedOperationExecutor

TERMINAL = "pre_dispatch_terminal"


class TerminalEventDeliveryTests(unpromoted._Unpromoted):
    @contextmanager
    def refusing_the_terminal_entry(self):
        write = self.service.audit.write_batch

        def batch(entries, **kwargs):
            taken = []
            for entry in entries:
                if TERMINAL in json.dumps(entry, default=str):
                    break
                taken.append(entry)
            return write(taken, **kwargs)

        with patch.object(self.service.audit, "write_batch", batch):
            yield

    def logged(self, declaration):
        """The terminal entries of this child in the audit log."""

        path = Path(self.service.audit.path)
        lines = path.read_text(encoding="utf-8").splitlines() if path.exists() else []
        return [
            line
            for line in lines
            if TERMINAL in line and declaration["child_id"] in line
        ]

    async def ended_with_the_terminal_entry_refused(self):
        self.lifecycle.mode = "success"
        plan = await self._grant(await self.reload())
        with self.refusing_the_terminal_entry(), patch.object(
            SharedOperationExecutor, "_validate_preflight", return_value="rejected"
        ):
            result = await self.service.apply(plan["plan_id"], plan["plan_hash"])
        task_id = result["task_id"]
        (declaration,) = self.runtime.children.declarations_for_task(task_id)
        events = [item["event_type"] for item in self.child(declaration).events]
        self.assertEqual(TERMINAL, events[-1])
        self.assertGreater(len(events), 1)
        self.assertFalse([name for name in events if "cancel" in name])
        self.assertEqual(1, self.undelivered(declaration))
        self.assertEqual([], self.logged(declaration))
        self.assertEqual([], self.rows())
        self.assertIn(self.task(task_id).state, unpromoted.writers.TERMINAL_TASK_STATES)
        self.assertEqual(0, self.lifecycle.dispatch_count)
        return task_id, declaration

    async def test_it_is_delivered_after_a_restart(self):
        task_id, declaration = await self.ended_with_the_terminal_entry_refused()
        parent, child = self.parent_bytes(task_id), self.child(declaration)
        with self.refusing_the_terminal_entry():
            self.restart()
            await self.runtime.recover_once("startup")
            await self.sweeps(unpromoted.PASSES)
        self.assertEqual(1, self.undelivered(declaration))
        self.clock.advance(hours=2)
        await self.sweeps(unpromoted.PASSES)
        await self.generic_sweep()
        self.assertEqual(0, self.undelivered(declaration))
        self.assertEqual(1, len(self.logged(declaration)))
        self.assertEqual(parent, self.parent_bytes(task_id))
        self.assertEqual(child.events, self.child(declaration).events)
        self.assertEqual([], self.rows())
        self.assertEqual(0, self.lifecycle.dispatch_count)

    async def test_another_change_is_not_blocked_meanwhile(self):
        """Control: the entry is owed, the next change still runs."""

        await self.ended_with_the_terminal_entry_refused()
        with self.refusing_the_terminal_entry():
            again = await self.reload_again()
        self.assertEqual("succeeded_verified", again["task_state"])


if __name__ == "__main__":
    unittest.main()
