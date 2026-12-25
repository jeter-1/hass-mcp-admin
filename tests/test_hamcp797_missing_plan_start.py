"""HAMCP-797 (F-A): a removed plan must not stop the add-on from starting.

The start runs one strict recovery pass before any listener opens. A sent
child whose lease has expired and whose plan is gone must not fail that pass.
The real ``create_application`` and ``_serve`` run here; only the listeners,
the Core probe and the background supervisors are replaced.
"""

from __future__ import annotations

import asyncio
import dataclasses
from pathlib import Path
import unittest
from unittest.mock import AsyncMock, patch

from tests import test_hamcp797_parent_writers as writers
from tests.test_readonly_upstream_gateway import settings

from ha_mcp_engineering import application
from ha_mcp_engineering.bulk_executor import BULK_EXECUTOR

STARTS = 3


class StartWithRemovedPlanTests(writers._Parents):
    async def start(self, retention_days=365):
        """One real start; returns the ports whose listener was reached."""

        root, listeners = Path(self.temp.name), []

        class Config:
            def __init__(self, app, **kwargs):
                self.port = kwargs["port"]

        class Server:
            def __init__(self, config):
                self.config, self.should_exit = config, False
                self.install_signal_handlers = lambda: None

            async def serve(self):
                listeners.append(self.config.port)

        async def forever(*_args, **_kwargs):
            await asyncio.Event().wait()

        configured = dataclasses.replace(
            settings(),
            audit_path=str(root / "audit.jsonl"),
            governance_path=str(root / "plans"),
            governance_retention_days=retention_days,
        )
        self.addCleanup(BULK_EXECUTOR.start)
        core = application.CORE_READMISSION
        with (
            patch.object(application.uvicorn, "Config", Config),
            patch.object(application.uvicorn, "Server", Server),
            patch.object(
                application, "create_mcp_listener",
                side_effect=lambda app, **kwargs: Server(Config(app, **kwargs)),
            ),
            patch.object(
                application, "create_approval_application", return_value=object()
            ),
            patch.object(
                application, "_supervise_upstream_reconciliation", side_effect=forever
            ),
            patch.object(application.TRACE_SNAPSHOTS, "start_poller", return_value=None),
            patch.object(core, "reconcile_until_initialized", AsyncMock()),
            patch.object(core, "supervise", side_effect=forever),
        ):
            await asyncio.wait_for(application._serve(configured), timeout=30)
        return listeners

    async def outcomes(self, **kwargs):
        seen = []
        for _ in range(STARTS):
            try:
                seen.append(sorted(await self.start(**kwargs)))
            except Exception as exc:
                seen.append(f"{type(exc).__name__}: {exc}")
        return seen

    async def test_a_start_with_the_plan_present_opens_the_listeners(self):
        await self.stranded_reload()
        self.assertEqual([[8100, 8110]] * STARTS, await self.outcomes())

    async def test_every_start_with_the_plan_removed_opens_the_listeners(self):
        task_id, _declaration = await self.stranded_reload()
        self.plan_path(self.task(task_id).plan_id).unlink()
        self.assertEqual([[8100, 8110]] * STARTS, await self.outcomes())


def tearDownModule():
    # HAMCP-288 and HAMCP-726: create_application installs the process-wide
    # secret-path redaction and known-secret set; reset both, so this module's
    # synthetic values do not reach another module in the same test process.
    from ha_mcp_engineering import secret_paths, secret_set

    secret_paths.reset()
    secret_set.reset()


if __name__ == "__main__":
    unittest.main()
