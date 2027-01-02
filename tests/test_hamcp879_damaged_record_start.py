"""HAMCP-879: a damaged governance record must not keep the server closed.

The real ``_serve`` runs here with both real listeners on loopback ports, a
real MCP client request and a loopback stand-in for Home Assistant that only
counts what reaches it. Every record is made up and written by the shipped
writers; the damage is done to a copy on disk.

Restricted mode: a stored plan, task, step record or lock store that cannot be
read at the start leaves the service out. Reads work, every governed change
and every direct control write is refused, and nothing in the process ends the
mode again: the next start decides.
"""

from __future__ import annotations

import asyncio
from contextlib import contextmanager, nullcontext
import dataclasses
import errno
from datetime import datetime, timedelta, timezone
import hashlib
import http.client
import json
import logging
import os
from pathlib import Path
import shutil
import signal
import socket
import tempfile
import time
import unittest
import uuid
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch
from urllib.parse import urlencode

import uvicorn

from tests import test_beta34_historical_policy_projection as beta34
from tests import test_hamcp192_observing_fix as _observing
from tests import test_hamcp297_device_configuration as devices
from tests import test_hamcp797_parent_writers as writers
from tests import test_hamcp797_release_audit as releases
from tests import test_hamcp797_start_mismatch as mismatch
from tests import test_hamcp797_unpromoted_hold as unpromoted
from tests import test_hamcp809_addon_lifecycle as addons
from tests import test_typed_helper_value as helpers
from tests import test_typed_power as power
from tests.hamcp069b_fixtures import AdmittingCore
from tests.hamcp878_fixtures import (
    DAMAGED,
    GONE,
    MIDDLE,
    OPENING,
    FailedListing,
)
from tests.test_readonly_upstream_gateway import SECRET, settings

from ha_mcp_engineering import application
from ha_mcp_engineering.approval_identity import (
    AdministratorVerdict,
    AdministratorVerifier,
)
from ha_mcp_engineering.bulk_executor import BULK_EXECUTOR
from ha_mcp_engineering.errors import ErrorCode, GovernanceError
from ha_mcp_engineering.f3.locks import (
    LockConflict,
    LockRecordCorrupt,
    LockStorageError,
)
from ha_mcp_engineering.f3.persistence import (
    BlindRedispatchProhibited,
    DuplicateExecutionActive,
    ExecutionClaimLost,
    ExecutionRecordCorrupt,
    ExecutionStorageError,
)
from ha_mcp_engineering.f3_runtime.repository import UnrecordedLockAuthorityError
from ha_mcp_engineering.governance import runtime as governance_runtime
from ha_mcp_engineering.governance.runtime import (
    GovernanceRuntime,
    damaged_records,
    storage_refusal_code,
)
from ha_mcp_engineering.governance.service import ChangeGovernanceService
from ha_mcp_engineering.governance.storage import (
    ChangePlanRepository,
    ChangePlanStorageError,
)
from ha_mcp_engineering.governance.task_storage import ExecutionTaskStorageError
from ha_mcp_engineering.ha_core_readmission.routes import CoreLeaseDecision

STARTS = 3
BACKUP_RULE = (
    "Restore an add-on backup only when more than 24 hours have passed since "
    "that backup finished. If not, stop the add-on and wait before you restore. "
    "The add-on starts by itself after a restore."
)
PLAN, TASK = "change_plan_storage_error", "execution_task_storage_error"
DIRECT = (
    application.FAN_OPERATIONS,
    application.POWER_OPERATIONS,
    application.HELPER_VALUE_OPERATIONS,
    application.DEVICE_CONFIGURATION_OPERATIONS,
)
INGRESS = {
    "x-ingress-path": "/api/hassio_ingress/sampletoken",
    "x-remote-user-id": "c" * 32,
}
GOVERNED_WRITES = (
    ("create_reload_plan", {"reload_target": "automation"}),
    ("create_home_assistant_restart_plan", {}),
    ("create_backup_plan", {}),
    ("approve_change_plan",
     {"plan_id": "a" * 32, "expected_plan_hash": "b" * 64}),
    ("apply_change_plan", {"plan_id": "a" * 32, "expected_plan_hash": "b" * 64}),
    ("rollback_change", {"plan_id": "a" * 32}),
    ("cancel_execution_task", {"task_id": "a" * 32}),
)


def direct_writes():
    def operation(number):
        return f"{int(time.time()):010d}-{number:032x}"

    return (
        ("control_fan", {"entity_id": "fan.sample", "action": "turn_on",
                         "operation_id": operation(1)}),
        ("control_power", {"entity_id": "switch.sample", "action": "turn_on",
                           "operation_id": operation(2)}),
        ("control_helper", {"entity_id": "input_boolean.sample",
                            "action": "turn_on", "operation_id": operation(3)}),
        ("control_device_configuration",
         {"entity_id": "number.sample", "action": "set_value", "value": "1",
          "operation_id": operation(4)}),
    )


def free_port(used=set()):  # noqa: B006 - one process-wide list, on purpose
    while True:
        with socket.socket() as probe:
            # The server listens on every address, so a port that is free on
            # the loopback address alone may still be taken.
            probe.bind(("0.0.0.0", 0))
            port = probe.getsockname()[1]
        if port not in used:
            used.add(port)
            return port


class _Core(AdmittingCore):
    def route_status(self, _requirements, **_kwargs):
        return {"available": True}

    def acquire(self, requirements, *, target=None, **_kwargs):
        return SimpleNamespace(requirements=tuple(requirements))

    def acquire_f3_decision(self, prepared, plan_created_at=None):
        return CoreLeaseDecision(
            authority=self.acquire_f3(prepared), refusal=None)


def _files(root):
    return {
        str(path.relative_to(root)): hashlib.sha256(path.read_bytes()).hexdigest()
        for path in Path(root).rglob("*")
        if path.is_file() and not path.name.endswith(".lock")
    }


def _one(root, suffix):
    (path,) = (item for item in Path(root).rglob("*") if item.name.endswith(suffix))
    return path


def _corrupt(path):
    path.write_text("{", encoding="utf-8")


def _unreadable(path):
    path.unlink()
    path.mkdir()


@contextmanager
def signal_handlers_kept():
    """Put the process's own signal handlers back at the end.

    Each of the two listeners installs its handlers and restores the ones it
    found. When the first one ends first, the second restores the handler of a
    server that has ended, and the next event stream in this process takes
    that for a shutdown and cuts its answer off.
    """

    from sse_starlette.sse import AppStatus

    kept = {number: signal.getsignal(number)
            for number in (signal.SIGINT, signal.SIGTERM)}
    try:
        yield
    finally:
        for number, handler in kept.items():
            signal.signal(number, handler)
        AppStatus.should_exit = False


class _Served(writers._Parents):
    CORE_GRANTS = ("route_status", "acquire", "consume", "revalidate", "release",
                   "finish")

    async def asyncSetUp(self):
        await super().asyncSetUp()
        self.addCleanup(BULK_EXECUTOR.start)
        self.ha_requests = []
        self.old = {}

    @property
    def root(self):
        return Path(self.temp.name) / "plans"

    async def finished_and_sent(self, *, age_hours=0, create=None):
        """One finished reload, then one sent change (a restart of Home
        Assistant Core) without a known result."""

        self.clock.value = datetime.now(timezone.utc) - timedelta(hours=age_hours)
        plan = await self._grant(await self.reload())
        done = await self.service.apply(plan["plan_id"], plan["plan_hash"])
        self.assertEqual("succeeded_verified", done["task_state"])
        self.clock.advance(seconds=60)
        plan_id, task_id, _declaration = await self.started(
            create or self.core_restart)
        self.finished_plan, self.finished_task = plan["plan_id"], done["task_id"]
        self.sent_plan, self.sent_task = plan_id, task_id
        self.good = Path(self.temp.name) / "good"
        shutil.copytree(self.root, self.good)

    async def old_records(self):
        """Two changes from 100 days ago, past the 90 days records are kept:
        a finished one, and a sent one that was left for a person to check."""

        self.clock.value = datetime.now(timezone.utc) - timedelta(days=100)
        plan = await self._grant(await self.reload())
        done = await self.service.apply(plan["plan_id"], plan["plan_hash"])
        self.clock.advance(seconds=60)
        answers = self.lifecycle.mode
        sent_plan, sent_task, _declaration = await self.started(self.core_restart)
        self.lifecycle.mode = answers
        self.clock.advance(hours=25)
        await self.runtime.recover_once("periodic")
        await self.generic_sweep()
        self.assertEqual([], self.lock_rows())
        for task_id, state in ((done["task_id"], "succeeded_verified"),
                               (sent_task, "manual_review_required")):
            path = _one(self.root, f".{task_id}.json")
            self.assertEqual(state, json.loads(path.read_bytes())["state"])
            self.old[path] = path.read_bytes()
        for plan_id in (plan["plan_id"], sent_plan):
            path = _one(self.root, f"{plan_id}.json")
            self.old[path] = path.read_bytes()

    def assert_old_records_kept(self):
        for path, stored in self.old.items():
            self.assertEqual(stored, path.read_bytes())

    async def assert_the_next_good_start_removes_them(self, probe=None):
        self.assert_old_records_kept()
        self.assertEqual(4, len(self.old))
        async def until_removed():
            result = await probe() if probe is not None else None
            # HAMCP-388: the cleanup follows the check that runs after the
            # listeners open.
            for _attempt in range(500):
                if not any(path.exists() for path in self.old):
                    break
                await asyncio.sleep(0.02)
            return result

        await self.served(until_removed)
        self.assertEqual([], [path for path in self.old if path.exists()])

    def lose_manifest(self, task_id):
        """Without its manifest a damaged change cannot be set aside
        (HAMCP-777), so the start refuses every governed change."""

        _one(self.root, f"{task_id}.manifest.json").unlink()

    def damage_task(self, task_id):
        _corrupt(_one(self.root, f".{task_id}.json"))
        self.lose_manifest(task_id)

    def restore(self):
        shutil.rmtree(self.root)
        shutil.copytree(self.good, self.root)

    def lock_rows(self):
        return json.loads(_one(self.root, "state.json").read_bytes())["records"]

    def configured(self, **changes):
        self.ha_port = free_port()
        return dataclasses.replace(
            settings(),
            **{
                "audit_path": str(Path(self.temp.name) / "audit.jsonl"),
                "audit_enabled": True,
                "governance_path": str(self.root),
                "governance_retention_days": 90,
                "port": free_port(),
                "ingress_port": free_port(),
                "ha_url": f"http://127.0.0.1:{self.ha_port}",
                **changes,
            },
        )

    async def served(self, probe=None, **changes):
        """One real start. Returns what ``probe`` returns while both real
        listeners accept connections, or raises what stopped the start."""

        configured = self.configured(**changes)
        self.ha_requests.clear()

        async def home_assistant(reader, writer):
            self.ha_requests.append((await reader.readline()).decode("latin1").strip())
            writer.write(b"HTTP/1.1 503 x\r\nContent-Length: 0\r\n"
                         b"Connection: close\r\n\r\n")
            await writer.drain()
            writer.close()

        async def forever(*_args, **_kwargs):
            await asyncio.Event().wait()

        from sse_starlette import sse
        from sse_starlette.sse import AppStatus

        AppStatus.should_exit = False
        AppStatus.should_exit_event = None
        application.get_registered_server()._session_manager = None
        core, admitting = application.CORE_READMISSION, _Core()
        make = application.create_ingress_web_application
        grants = self.CORE_GRANTS
        peer = await asyncio.start_server(home_assistant, "127.0.0.1", self.ha_port)
        for name in grants:
            setattr(core, name, getattr(admitting, name))
        self.verdict = AdministratorVerdict.ADMINISTRATOR
        with (
            signal_handlers_kept(),
            # Several starts share this process: the stream watcher of an
            # earlier start must not take its ended server for this one.
            patch.object(sse, "_get_uvicorn_server", lambda: None),
            patch.object(
                application, "create_ingress_web_application",
                lambda *args, **kwargs: make(
                    *args, **{**kwargs, "allowed_peers": ("127.0.0.1",)}),
            ),
            patch.object(core, "reconcile_until_initialized", AsyncMock()),
            patch.object(core, "supervise", side_effect=forever),
            patch.object(AdministratorVerifier, "verify",
                         AsyncMock(side_effect=lambda *_a, **_k: self.verdict)),
        ):
            process = asyncio.create_task(application._serve(configured))
            try:
                for port in (configured.port, configured.ingress_port):
                    for _attempt in range(600):
                        if process.done():
                            await process
                            self.fail("the server ended")
                        try:
                            _reader, writer = await asyncio.open_connection(
                                "127.0.0.1", port)
                        except OSError:
                            await asyncio.sleep(0.02)
                            continue
                        writer.close()
                        break
                    else:
                        self.fail("a listener did not open")
                self.port, self.ingress = configured.port, configured.ingress_port
                return await probe() if probe is not None else None
            finally:
                process.cancel()
                await asyncio.gather(process, return_exceptions=True)
                peer.close()
                for name in grants:
                    core.__dict__.pop(name, None)

    async def http(self, port, method, path, body=None, headers=None):
        def send():
            connection = http.client.HTTPConnection("127.0.0.1", port, timeout=30)
            try:
                connection.request(method, path, body, headers or {})
                response = connection.getresponse()
                return response.status, response.read().decode()
            finally:
                connection.close()

        return await asyncio.to_thread(send)

    async def ready(self):
        status, body = await self.http(self.port, "GET", "/ready")
        return status, json.loads(body)

    async def page(self, path, method="GET", body=None, **headers):
        if body is not None:
            headers["content-type"] = "application/x-www-form-urlencoded"
        return await self.http(self.ingress, method, path, body, {**INGRESS, **headers})

    async def rpc(self, method, params):
        status, body = await self.http(
            self.port, "POST", f"/{SECRET}/mcp",
            json.dumps({"jsonrpc": "2.0", "id": 1, "method": method,
                        "params": params}),
            {"content-type": "application/json",
             "accept": "application/json, text/event-stream"},
        )
        self.assertEqual(200, status, body[:300])
        if "data:" in body[:200]:
            body = next(line[5:] for line in body.splitlines()
                        if line.startswith("data:"))
        return json.loads(body)["result"]

    async def tool(self, name, arguments=None):
        """The structured answer of one tool, or its plain text."""

        result = await self.rpc("tools/call",
                                {"name": name, "arguments": arguments or {}})
        text = result["content"][0]["text"]
        try:
            return json.loads(text)
        except ValueError:
            return {"success": not result.get("isError"), "text": text}

    async def health(self):
        return (await self.tool("get_server_health"))["data"]


class SignalHandlersTests(unittest.TestCase):
    def test_a_start_leaves_no_ended_server_behind(self):
        """The listeners end in the order that leaves a handler behind."""

        from sse_starlette import sse

        def two_listeners_end():
            servers = [uvicorn.Server(uvicorn.Config(lambda: None))
                       for _ in range(2)]
            captured = [server.capture_signals() for server in servers]
            for capture in captured:
                capture.__enter__()
            for server, capture in zip(servers, captured):
                server.should_exit = True
                capture.__exit__(None, None, None)
            return servers[0]

        before = signal.getsignal(signal.SIGTERM), signal.getsignal(signal.SIGINT)
        with signal_handlers_kept():
            first = two_listeners_end()
            self.assertIs(first, sse._get_uvicorn_server())
        self.assertIsNone(sse._get_uvicorn_server())
        self.assertEqual(
            before, (signal.getsignal(signal.SIGTERM), signal.getsignal(signal.SIGINT)))


class DamagedRecordStartTests(_Served):
    def damages(self):
        """name -> (what is done to the store, code, named record, settings)."""

        def child():
            for path in self.root.rglob("*.child.json"):
                _corrupt(path)

        def plan(damage):
            damage(_one(self.root, f"{self.sent_plan}.json"))
            self.lose_manifest(self.sent_task)

        def file(suffix, data):
            return lambda: _one(self.root, suffix).write_bytes(data)

        def steps(data):
            def damage():
                for path in self.root.rglob("*.child.json"):
                    path.write_bytes(data)
            return damage

        # HAMCP-878: text that is no UTF-8, or nested too deep for the reader.
        unread = {}
        for how in ("bad encoding", "nested too deep"):
            data = DAMAGED[how]
            unread.update({
                f"step records, {how}": (steps(data), TASK, None, {}),
                f"manifest, {how}": (
                    file(f"{self.sent_task}.manifest.json", data), TASK, None, {}),
                f"lock store, {how}": (
                    file("state.json", data), TASK, ("lock_store", None), {}),
            })
        return {
            **unread,
            "task corrupt": (
                lambda: self.damage_task(self.sent_task),
                TASK, ("execution_task", self.sent_task), {}),
            "plan corrupt": (
                lambda: plan(_corrupt),
                TASK, ("change_plan", self.sent_plan), {}),
            "plan unreadable": (
                lambda: plan(_unreadable),
                TASK, ("change_plan", self.sent_plan), {}),
            "manifest gone": (
                lambda: _one(self.root, f"{self.sent_task}.manifest.json").unlink(),
                TASK, None, {}),
            "step records corrupt": (child, TASK, None, {}),
            "lock store corrupt": (
                lambda: _corrupt(_one(self.root, "state.json")),
                TASK, ("lock_store", None), {}),
            "a stored value is now a secret": (
                lambda: self.lose_manifest(self.sent_task),
                TASK, None, {"ha_token": self.sent_plan}),
        }

    async def restricted_start(self, code, record, changes, disk=None):
        rows = self.root.rglob("state.json")
        locks = [path.read_bytes() for path in rows]

        async def probe():
            status, body = await self.ready()
            self.assertEqual(200, status, body)
            self.assertIs(True, body["accepting_mcp_requests"])
            self.assertIs(False, body["f3_execution_ready"])
            self.assertEqual("ready_f3_execution_unavailable", body["status"])
            runtime = application.GOVERNANCE
            self.assertIsNone(runtime.service)
            self.assertEqual(code, runtime.storage_error)
            fault = runtime.readiness_state()["governance_storage"]
            named = [(item["kind"], item["record_id"]) for item in fault["records"]]
            if record is not None:
                self.assertIn(record, named)
            health = await self.health()
            self.assertEqual("unavailable", health["governance"]["status"])

        with disk or nullcontext():
            await self.served(probe, **changes)
        self.assertEqual([], [item for item in self.ha_requests
                              if not item.startswith("GET ")])
        self.assertEqual(
            locks, [path.read_bytes() for path in self.root.rglob("state.json")])
        self.assert_old_records_kept()

    async def test_a_folder_that_cannot_be_listed(self):
        """Nothing is damaged, but one folder does not say so: every governed
        change is off, and health says that its list may be too short."""

        await self.old_records()
        await self.finished_and_sent()
        operational = self.root / "operational-administration-v3"
        tasks = self.root / "execution-tasks-v1"
        folders = (self.root, operational, tasks, self.root / "quarantine",
                   operational / "quarantine", tasks / "quarantine",
                   self.root / "f3-child-execution-v1")
        for folder in folders:
            folder.mkdir(exist_ok=True)
        for folder in folders:
            for how in (OPENING, MIDDLE):
                with self.subTest(folder=folder.relative_to(self.root), how=how):
                    before = _files(self.root)
                    failed = FailedListing(folder, how)
                    await self.restricted_start(
                        TASK, None, {}, patch.object(os, "scandir", failed))
                    self.assertTrue(failed.failed)
                    fault = application.GOVERNANCE.readiness_state()[
                        "governance_storage"]
                    self.assertIs(True, fault["records_truncated"])
                    self.assertEqual(before, _files(self.root))

    async def test_each_damage_opens_the_server_on_starts_one_two_and_three(self):
        await self.old_records()
        await self.finished_and_sent()
        for name, (damage, code, record, changes) in self.damages().items():
            with self.subTest(damage=name):
                self.restore()
                damage()
                stored = None
                for start in range(STARTS):
                    with self.subTest(start=start + 1):
                        await self.restricted_start(code, record, changes)
                        # The first failed read may move a damaged file into
                        # quarantine, as before; later starts change nothing.
                        if stored is not None:
                            self.assertEqual(stored, _files(self.root))
                        stored = _files(self.root)
        self.restore()
        await self.assert_the_next_good_start_removes_them()

    async def test_an_old_sent_change_gets_no_deadline_written(self):
        await self.finished_and_sent(age_hours=48)
        self.damage_task(self.finished_task)
        await self.restricted_start(TASK, ("execution_task", self.finished_task), {})
        sent = _one(self.root, f".{self.sent_task}.json").read_bytes()
        self.assertEqual(
            _one(self.good, f".{self.sent_task}.json").read_bytes(), sent)

        # The add-on backup is restored: the next start goes on, sends nothing
        # and settles the old change.
        self.restore()

        async def probe():
            self.assertEqual("ready", (await self.ready())[1]["status"])
            self.assertIsNotNone(application.GOVERNANCE.service)
            self.assertIs(True, (await self.tool("list_change_plans"))["success"])
            self.assertNotIn(
                "governance_storage", application.GOVERNANCE.readiness_state())
            for control in DIRECT:
                self.assertIs(control.service, control.require())

        await self.served(probe)
        self.assertEqual([], [item for item in self.ha_requests
                              if not item.startswith("GET ")])
        self.assertEqual("manual_review_required", json.loads(
            _one(self.root, f".{self.sent_task}.json").read_bytes())["state"])
        self.assertEqual([], self.lock_rows())

    async def test_the_damaged_plan_of_a_finished_change_still_opens_normally(self):
        await self.finished_and_sent()

        def other_record():
            """The file holds the whole record of another plan."""
            _one(self.root, f"{self.finished_plan}.json").write_bytes(
                _one(self.root, f"{self.sent_plan}.json").read_bytes())

        async def probe():
            self.assertEqual("ready", (await self.ready())[1]["status"])
            self.assertIsNotNone(application.GOVERNANCE.service)

        for name, damage in (
            ("corrupt", lambda: _corrupt(
                _one(self.root, f"{self.finished_plan}.json"))),
            ("another record", other_record),
        ):
            self.restore()
            damage()
            for start in range(STARTS):
                with self.subTest(damage=name, start=start + 1):
                    await self.served(probe)

    async def test_any_other_error_still_stops_the_start(self):
        await self.finished_and_sent()
        for owner, name in (
            (application.FAN_OPERATIONS, "configure"),
            (application.GOVERNANCE, "configure"),
            (application.RELIABILITY_ANALYSIS, "configure"),
        ):
            with self.subTest(owner=type(owner).__name__), patch.object(
                owner, name, side_effect=RuntimeError("made-up other error")
            ), self.assertRaisesRegex(RuntimeError, "made-up other error"):
                await self.served()
        from ha_mcp_engineering.f3_runtime.runtime import F3RuntimeIntegration

        for error in (RuntimeError("made-up other error"),
                      DuplicateExecutionActive("made-up other error"),
                      BlindRedispatchProhibited("made-up other error"),
                      ExecutionClaimLost("made-up other error"),
                      LockConflict(("home_assistant:core",))):
            with self.subTest(error=type(error).__name__), patch.object(
                F3RuntimeIntegration, "recover_once", side_effect=error
            ), self.assertRaises(type(error)):
                await self.served()


class HalfReleasedHoldStartTests(mismatch._Facts, _Served, releases._Releases):
    """OBSERVABILITY.md: a decided release of two locks, stopped before the
    locks go, whose holds no longer match the record."""

    restricted_start = DamagedRecordStartTests.restricted_start

    async def test_holds_that_are_gone_or_have_two_owners_open_the_server(self):
        await self.old_records()
        self.clock.value = datetime.now(timezone.utc) - timedelta(hours=26)
        declaration = await mismatch.TwoTokenReleaseTests.decided(self)
        good = Path(self.temp.name) / "good"
        shutil.copytree(self.root, good)
        last = unpromoted.KEY

        def one_gone(row):
            return None if row["key"] == last else False

        def two_owners(row):
            if row["key"] == last:
                row["owner_id"] = "runtime-" + "0" * 32

        for name, change in (("one gone", one_gone), ("two owners", two_owners)):
            shutil.rmtree(self.root)
            shutil.copytree(good, self.root)
            self.edit_rows(change)
            facts = self.stored(declaration)
            for start in range(STARTS):
                with self.subTest(name, start=start + 1):
                    await self.restricted_start(TASK, None, {})
                    self.assert_unchanged(facts, declaration)

        # The untouched release still completes at a normal start.
        shutil.rmtree(self.root)
        shutil.copytree(good, self.root)

        async def probe():
            self.assertIsNotNone(application.GOVERNANCE.service)

        await self.assert_the_next_good_start_removes_them(probe)
        self.assertEqual([], self.lock_rows())


class CleanUpAtTheStartTests(_Served):
    """Ended records past their retention time go in the last step of a start,
    and only when that start left governed changes on."""

    async def asyncSetUp(self):
        await super().asyncSetUp()
        await self.old_records()
        await self.finished_and_sent()

    async def test_nothing_goes_while_the_controls_cannot_use_their_locks(self):
        """The last thing that can turn changes off without an exception."""

        from ha_mcp_engineering.f3_runtime.runtime import F3RuntimeIntegration
        recover = F3RuntimeIntegration.recover_once

        async def with_a_fault(runtime, trigger):
            await recover(runtime, trigger)
            runtime._readiness_fault("made_up")

        async def probe():
            self.assertIsNotNone(application.GOVERNANCE.service)
            self.assertIs(False, (await self.ready())[1]["f3_execution_ready"])

        with patch.object(F3RuntimeIntegration, "recover_once", with_a_fault):
            for _start in range(STARTS):
                await self.served(probe)
                self.assert_old_records_kept()
        await self.assert_the_next_good_start_removes_them()

    async def test_an_error_leaves_the_server_and_the_changes_on(self):
        async def probe():
            self.assertEqual("ready", (await self.ready())[1]["status"])
            self.assertIsNotNone(application.GOVERNANCE.service)
            self.assertIs(True, (await self.tool("list_change_plans"))["success"])

        for error in (OSError("made up"), ChangePlanStorageError("made up"),
                      ExecutionStorageError("made up")):
            with self.subTest(error=type(error).__name__), patch.object(
                ChangePlanRepository, "cleanup", side_effect=error
            ), patch.object(application, "log_event") as log:
                await self.served(probe)
                (call,) = [item for item in log.call_args_list
                           if item.args[2] == "governance_retention_failed"]
                self.assertEqual(logging.WARNING, call.args[1])
                self.assertEqual(
                    {"trigger": "startup", "error_type": type(error).__name__},
                    call.kwargs["context"])
        await self.assert_the_next_good_start_removes_them(probe)

    async def test_the_lists_and_health_are_right_after_the_clean_up(self):
        kept = {self.finished_plan, self.sent_plan}

        async def probe():
            service = application.GOVERNANCE.service
            # HAMCP-388: the cleanup follows the check, after the port opens.
            for _attempt in range(500):
                if service.store_checked and not any(
                        path.exists() for path in self.old):
                    break
                await asyncio.sleep(0.02)
            self.assertEqual(kept, {
                plan["plan_id"] for plan in
                (await self.tool("list_change_plans"))["data"]["plans"]})
            governance = (await self.health())["governance"]
            self.assertEqual(2, governance["total_plans"])
            self.assertEqual(2, governance["execution_tasks"]["record_count"])
            self.assertEqual(2, service.health_summary()["total_plans"])

        await self.assert_the_next_good_start_removes_them(probe)


class CleanUpIndexTests(unittest.TestCase):
    """The plan indexes are built before the clean-up, so it corrects them."""

    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name) / "plans"
        self.root.mkdir()
        self.today = datetime(2026, 12, 1, tzinfo=timezone.utc)
        self.ids = {}
        for number, (name, valid, recent) in enumerate((
            ("old", True, False), ("recent", True, True),
            ("old failing", False, False), ("recent failing", False, True),
        )):
            value = json.loads(beta34.FIXTURE_PATHS[1].read_bytes())
            if number:
                value["plan_id"] = f"{number:032x}"
                value["target"]["target_id"] = value["plan_id"]
                beta34.HistoricalPolicyProjectionTests._rebind_snapshot_hashes(value)
            if not valid:
                value["approval"]["policy_class"] = "standard_admin"
            if recent:
                value["updated_at"] = "2026-11-30T00:00:00+00:00"
            self.ids[name] = value["plan_id"]
            (self.root / f"{value['plan_id']}.json").write_text(
                json.dumps(value, sort_keys=True, separators=(",", ":")))

    def service(self):
        return ChangeGovernanceService(
            ChangePlanRepository(self.root), beta34._NoWriteGateway(),
            now=lambda: self.today)

    def clean(self, service):
        """Without F3 nothing is removed; here it says that nothing is needed."""

        with patch.object(service, "f3_runtime", SimpleNamespace(
            plans_still_needed=lambda plan_ids: frozenset()
        )):
            return service.run_retention_cleanup()

    def seen(self, service):
        listed = service.list_plans(limit=100)
        health = service.health_summary()
        return {
            "index": service.projection_index_status(),
            "plans": sorted(plan["plan_id"] for plan in listed["plans"]),
            "failures": listed["projection_failure_count"],
            **{name: health[name] for name in (
                "total_plans", "projection_failure_count",
                "historical_policy_snapshot_compatibility",
                "plans_by_policy_class")},
        }

    def test_the_indexes_equal_those_of_a_new_start(self):
        service = self.service()
        before = self.seen(service)
        self.assertEqual(4, before["total_plans"])
        self.assertEqual({self.ids["old failing"], self.ids["recent failing"]},
                         before["index"]["failure_plan_ids"])
        self.assertEqual(2, before["historical_policy_snapshot_compatibility"][
            "compatible_count"])
        rebuilt = service._projection_index_rebuild_count
        self.assertEqual(2, self.clean(service))
        # Right at once, without reading every plan again.
        self.assertEqual({"current": True,
                          "failure_plan_ids": {self.ids["recent failing"]}},
                         service.projection_index_status())
        self.assertEqual(rebuilt, service._projection_index_rebuild_count)
        self.assertEqual({self.ids["recent"]},
                         set(service._historical_policy_projection_index))
        after = self.seen(service)
        self.assertEqual(2, after["total_plans"])
        self.assertEqual(1, after["historical_policy_snapshot_compatibility"][
            "compatible_count"])
        self.assertEqual(self.seen(self.service()), after)
        self.assertEqual(0, self.clean(service))

    def test_the_indexes_are_right_when_the_plan_clean_up_stops_half_way(self):
        service = self.service()
        service.health_summary()  # The check that comes before every clean-up.
        real = service.repository.cleanup

        def removes_then_fails(**arguments):
            real(**arguments)
            raise OSError("made up")

        with patch.object(service.repository, "cleanup", removes_then_fails), \
                self.assertRaises(OSError):
            self.clean(service)
        self.assertEqual({self.ids["recent failing"]},
                         service.projection_index_status()["failure_plan_ids"])
        self.assertEqual({self.ids["recent"]},
                         set(service._historical_policy_projection_index))

    def test_the_indexes_are_right_when_the_tasks_cannot_be_cleaned(self):
        service = self.service()
        service.health_summary()
        with patch.object(service.task_repository, "cleanup",
                          side_effect=OSError("made up")), self.assertRaises(OSError):
            self.clean(service)
        self.assertEqual({self.ids["recent failing"]},
                         service.projection_index_status()["failure_plan_ids"])


class RestrictedModeTests(_Served):
    async def asyncSetUp(self):
        await super().asyncSetUp()
        await self.finished_and_sent()
        self.damage_task(self.sent_task)

    async def test_reads_answer_and_every_change_is_refused(self):
        async def probe():
            before = _files(self.root)
            tools = (await self.rpc("tools/list", {}))["tools"]
            self.assertGreater(len(tools), 100)
            for name in ("get_audit_log", "get_server_health", "list_capabilities"):
                with self.subTest(read=name):
                    self.assertIs(True, (await self.tool(name))["success"])
            for name, arguments in (*GOVERNED_WRITES, *direct_writes()):
                with self.subTest(write=name):
                    answer = await self.tool(name, arguments)
                    self.assertIs(False, answer["success"])
                    self.assertEqual(TASK, answer["error_code"])
            self.assertEqual(before, _files(self.root))

        await self.served(probe)
        self.assertEqual([], self.ha_requests)

    async def test_a_handoff_says_that_the_plans_could_not_be_read(self):
        async def probe():
            for asked in ({}, {"change_plan_ids": [self.sent_plan]}):
                with self.subTest(asked=asked):
                    answer = await self.tool("handoff_generation", asked)
                    self.assertIs(True, answer["success"], answer)
                    text = json.dumps(answer)
                    self.assertNotIn("requested_plan_not_found", text)
                    self.assertNotIn("was not found", text)
                    rows = {row["source_type"]: row["completeness"]
                            for row in answer["data"]["source_coverage_matrix"]}
                    self.assertEqual("failed", rows["governance_plans"])
                    self.assertEqual("failed", rows["change_verification"])

        await self.served(probe)

    async def test_the_two_writes_that_stay_on_the_server_still_work(self):
        async def probe():
            before = _files(self.root)
            watches = await self.tool(
                "set_automation_trace_watch", {"action": "list"})
            self.assertIs(True, watches["success"], watches)
            # The made-up Home Assistant answers nothing, so the capture ends
            # there and not at the refusal of governed changes.
            baseline = await self.tool("capture_automation_baseline")
            self.assertNotIn(baseline.get("error_code"), (TASK, PLAN))
            self.assertEqual(before, _files(self.root))

        await self.served(probe)

    async def test_health_says_what_is_wrong_and_what_to_do(self):
        async def probe():
            for governance in (
                (await self.health())["governance"],
                application.GOVERNANCE.health_summary(),
            ):
                self.assertEqual("unavailable", governance["status"])
                self.assertEqual("error", governance["storage_status"])
                f3 = governance["f3"]
                self.assertEqual("unavailable", f3["status"])
                self.assertIs(False, f3["execution_ready"])
                self.assertEqual({"status": "not_checked"}, f3["downgrade_inventory"])
                readiness = f3["readiness"]
                self.assertEqual("faulted", readiness["status"])
                self.assertEqual(["governance_storage"], readiness["faults"])
                fault = readiness["governance_storage"]
                self.assertEqual(TASK, fault["error_code"])
                self.assertEqual(
                    [{"kind": "execution_task", "record_id": self.sent_task,
                      "state": "unreadable"}], fault["records"])
                self.assertIn("Restart the add-on once", fault["next_step"])
                self.assertIn("restore the add-on backup", fault["next_step"])
                self.assertIn(BACKUP_RULE, fault["next_step"])
                self.assertNotIn("delet", fault["next_step"])
                self.assertNotIn("first check", fault["next_step"])

        await self.served(probe)

    async def test_the_health_section_says_that_it_is_unavailable(self):
        """HAMCP-893: the section read alone has the same state as in full."""

        async def probe():
            section = "operational_administration"
            answer = await self.tool("get_server_health", {"detail": section})
            self.assertIs(True, answer["success"], answer)
            data = answer["data"]
            self.assertEqual(section, data["section"])
            self.assertIs(True, data["available"])
            self.assertEqual(
                {"section", "available", "governance",
                 "full_detail_available"}, set(data))
            governance = data["governance"]
            self.assertEqual({"status", section}, set(governance))
            self.assertEqual("unavailable", governance["status"])
            full = (await self.health())["governance"]
            self.assertEqual(full[section], governance[section])

        await self.served(probe)

    async def test_compact_health_names_the_state_too(self):
        async def probe():
            answer = await self.tool("get_server_health", {"detail": "compact"})
            governance = answer["data"]["governance"]
            self.assertEqual("unavailable", governance["status"])
            fault = governance["f3"]["readiness"]["governance_storage"]
            self.assertEqual(TASK, fault["error_code"])
            self.assertEqual({"status": "not_checked"},
                             governance["f3"]["downgrade_inventory"])

        await self.served(probe)

    async def test_approval_pages_refuse_plainly(self):
        async def probe():
            step = "a" * 64
            for path in ("/", "/f3", f"/plans/{self.sent_plan}", f"/f3/{step}",
                         # HAMCP-900: nobody could look, whatever the record.
                         f"/records/change_plan/{self.sent_plan}",
                         f"/records/execution_task/{self.sent_task}",
                         f"/records/execution_task/{'0' * 32}"):
                with self.subTest(page=path):
                    status, body = await self.page(path)
                    self.assertEqual(503, status)
                    self.assertIn("Governed changes are refused", body)
                    self.assertIn(TASK, body)
                    self.assertIn(BACKUP_RULE, body)
                    self.assertNotIn("Traceback", body)
                    self.assertNotIn("No governance record", body)
            # The page of stuck records has its own plain refusal.
            status, body = await self.page("/records")
            self.assertEqual(503, status)
            self.assertIn("Health reports the cause", body)
            for path, expected in (
                (f"/plans/{self.sent_plan}/approve", 409),
                (f"/plans/{self.sent_plan}/reject", 409),
                (f"/f3/{step}/reconcile", 400),
                (f"/records/execution_task/{self.sent_task}/acknowledge", 503),
            ):
                with self.subTest(post=path):
                    status, body = await self.page(path, "POST", "csrf=x&nonce=y")
                    self.assertEqual(expected, status, body)
                    self.assertNotIn("Traceback", body)
            self.assertEqual(200, (await self.page("/typed"))[0])

        await self.served(probe)

    async def test_a_refused_login_keeps_its_audit_entry(self):
        async def probe():
            self.verdict = AdministratorVerdict.NOT_ADMINISTRATOR
            self.assertEqual(403, (await self.page("/"))[0])

        await self.served(probe)
        audit = (Path(self.temp.name) / "audit.jsonl").read_text(encoding="utf-8")
        self.assertEqual(1, audit.count("ingress_approval_identity_refused"))

    async def test_the_mode_lasts_until_the_next_start(self):
        async def probe():
            self.restore()
            for _pass in range(2):
                await application._run_f3_recovery_pass("periodic")
            self.assertIsNone(application.GOVERNANCE.service)
            self.assertEqual(TASK, application.GOVERNANCE.storage_error)
            answer = await self.tool("create_backup_plan")
            self.assertEqual(TASK, answer["error_code"])
            self.assertEqual(_files(self.good), _files(self.root))

        await self.served(probe)


class AddonRestartTests(_Served):
    """HAMCP-860 sends an add-on restart through Supervisor. While governed
    changes are off, neither a new nor an approved one reaches it."""

    SLUGS = ("core_vlc", "self")
    # Also what is asked for right before a send.
    CORE_GRANTS = (*_Served.CORE_GRANTS, "reconcile_once", "acquire_f3",
                   "acquire_f3_decision")

    async def asyncSetUp(self):
        await super().asyncSetUp()
        self.supervisor = addons.self_supervisor()
        for item in (
            patch.object(governance_runtime.supervisor_addons,
                         "SupervisorRestTransport", lambda **_: self.supervisor),
            patch.object(
                governance_runtime.SupervisorSelfAddonIdentityResolver, "resolve",
                AsyncMock(return_value=addons.SELF)),
        ):
            item.start()
            self.addCleanup(item.stop)
        # A finished change, so that a lock store exists.
        plan = await self._grant(await self.reload())
        await self.service.apply(plan["plan_id"], plan["plan_hash"])

    async def approved(self, slugs=SLUGS):
        plans = []
        for slug in slugs:
            answer = await self.tool(
                "create_addon_restart_plan", {"addon_slug": slug})
            self.assertIs(True, answer["success"], answer)
            with patch.object(self, "service", application.GOVERNANCE.require()):
                plan = await self._grant(answer["data"])
            plans.append((plan["plan_id"], plan["plan_hash"]))
        return plans

    async def test_no_restart_is_sent_until_the_store_is_repaired(self):
        plans = await self.served(self.approved)
        self.assertEqual([], self.supervisor.posts)
        state = _one(self.root, "state.json")
        stored = state.read_bytes()

        async def refused():
            before = _files(self.root)
            for slug, (plan_id, plan_hash) in zip(self.SLUGS, plans, strict=True):
                for name, arguments in (
                    ("create_addon_restart_plan", {"addon_slug": slug}),
                    ("apply_change_plan",
                     {"plan_id": plan_id, "expected_plan_hash": plan_hash}),
                ):
                    with self.subTest(slug=slug, write=name):
                        answer = await self.tool(name, arguments)
                        self.assertIs(False, answer["success"])
                        self.assertEqual(TASK, answer["error_code"])
            self.assertEqual(before, _files(self.root))

        async def apply(plan):
            plan_id, plan_hash = plan
            answer = await self.tool(
                "apply_change_plan",
                {"plan_id": plan_id, "expected_plan_hash": plan_hash})
            return answer["data"]["task_state"]

        async def sent():
            other, itself = plans
            # HAMCP-388: no restart is proven before the check of the records.
            service = application.GOVERNANCE.require()
            for _ in range(600):
                if service.store_checked:
                    break
                await asyncio.sleep(0.05)
            self.assertTrue(service.store_checked)
            self.assertEqual("succeeded_verified", await apply(other))
            self.assertEqual([other_post], self.supervisor.posts)
            # A plan to restart Engineering itself ends with the process.
            self.assertEqual("failed_pre_dispatch", await apply(itself))
            self.assertEqual([other_post], self.supervisor.posts)
            (itself,) = await self.approved(("self",))
            await apply(itself)

        other_post = ("/addons/{}/restart", ("core_vlc",))
        _corrupt(state)
        self.supervisor.requests.clear()
        await self.served(refused)
        # Not even a read of the add-on.
        self.assertEqual([], self.supervisor.requests)
        self.assertEqual([], self.ha_requests)
        state.write_bytes(stored)
        await self.served(sent)
        self.assertEqual(
            [other_post, ("/addons/self/restart", ())], self.supervisor.posts)


class ApprovalPagesInNormalOperationTests(unittest.TestCase):
    def test_only_the_mode_adds_its_own_answer(self):
        for code in (None, TASK):
            runtime = GovernanceRuntime()
            if code is not None:
                runtime.restrict(code)
            with self.subTest(code=code), patch.object(
                application, "GOVERNANCE", runtime
            ):
                web = application.create_approval_application(settings())
                self.assertIs(
                    code is not None,
                    application.GovernanceError in web.exception_handlers)


class DirectControlInTheModeTests(_Served):
    """A fan task on the same store, while a governed change is damaged."""

    async def asyncSetUp(self):
        await super().asyncSetUp()
        # A sent reload does not share a lock with a fan; a restart does.
        await self.finished_and_sent(create=self.reload)
        self.fan = fan = _observing.ObservingFixture()
        fan.tmp = SimpleNamespace(name=str(self.root))
        fan.clock, fan.core = _observing.Clock(), _observing.Core()
        fan.clock.value = datetime.now(timezone.utc) - timedelta(hours=1)
        fan.transport = _observing.SlowFanTransport(fan.clock, None)
        fan.provider = fan.transport.provider(_observing.FanProvider)
        fan.audit = _observing.RecordingAudit()
        fan.service = fan.build()
        self.addAsyncCleanup(fan.service.close)
        fan.telemetry, token = _observing.begin_request("synthetic-hamcp879")
        self.addCleanup(_observing.end_request, token)

    def governed_rows(self, task_id):
        return [row for row in self.lock_rows() if row["task_id"] != task_id]

    async def test_a_waiting_fan_task_settles_and_its_hold_can_be_released(self):
        request = self.fan.request()
        await self.fan.call(request)
        self.assertEqual(1, self.fan.transport.writes)
        self.assertFalse(self.fan.service.receipt(request.task_id)["terminal"])
        self.damage_task(self.sent_task)
        governed = self.governed_rows(request.task_id)
        self.assertGreater(len(governed), 0)

        async def probe():
            with patch.object(application.FAN_OPERATIONS, "service", self.fan.service):
                await self.settle_and_release(request, governed)

        await self.served(probe)
        self.assertEqual(governed, self.lock_rows())
        self.assertEqual(1, self.fan.transport.writes)

    async def settle_and_release(self, request, governed):
        answer = await self.tool("get_execution_task", {"task_id": request.task_id})
        self.assertIs(True, answer["success"])
        for _pass in range(20):
            self.fan.clock.advance(30)
            await application._run_f3_recovery_pass("periodic")
            receipt = self.fan.service.receipt(request.task_id)
            if receipt["terminal"]:
                break
        self.assertEqual("manual_review_required", receipt["terminal_outcome"])
        self.assertEqual(governed, self.governed_rows(request.task_id))
        self.assertEqual(
            [True], [row.conflict_hold for row in self.fan.owned(request.task_id)])

        # No new write, also not on another fan.
        for name, arguments in direct_writes():
            answer = await self.tool(name, arguments)
            self.assertEqual(TASK, answer["error_code"], name)

        # The administrator's own release page still works for this hold only.
        path = f"/typed/fan/{request.task_id}"
        status, body = await self.page(path)
        self.assertEqual(200, status)
        form = _observing.HoldReleaseIngressTests.form(body)
        status, body = await self.page(path + "/release", "POST", urlencode(form))
        self.assertEqual(200, status, body)
        self.assertEqual([], self.fan.owned(request.task_id))
        self.assertEqual(governed, self.lock_rows())

    async def test_a_control_recovers_the_same_without_a_governed_pass(self):
        """At a start the controls go first. Alone, before or after the pass of
        the governed changes: the same task result, the same rows left."""

        request = self.fan.request()
        await self.fan.call(request)
        await self.fan.service.close()
        waiting = Path(self.temp.name) / "waiting"
        shutil.copytree(self.root, waiting)
        began = self.fan.clock.value
        results = {}
        for order in (("fan",), ("fan", "governed"), ("governed", "fan")):
            shutil.rmtree(self.root)
            shutil.copytree(waiting, self.root)
            self.fan.clock.value = began
            self.fan.service = self.fan.build()
            self.restart()
            passes = {"fan": self.fan.service.recover_once,
                      "governed": lambda: self.runtime.recover_once("startup")}
            seen = []
            for _pass in range(20):
                self.fan.clock.advance(30)
                for name in order:
                    await passes[name]()
                receipt = self.fan.service.receipt(request.task_id)
                seen.append((receipt["terminal_outcome"], [
                    (row.key, row.conflict_hold)
                    for row in self.fan.owned(request.task_id)]))
                if receipt["terminal"]:
                    break
            self.assertEqual("manual_review_required", seen[-1][0])
            self.assertEqual([True], [held for _key, held in seen[-1][1]])
            self.assertGreater(len(seen), 1)
            results[order] = seen
        self.assertEqual(1, self.fan.transport.writes)
        first, *others = results.values()
        self.assertEqual([first] * 2, others)

    async def test_a_control_that_cannot_open_its_locks_turns_changes_off(self):
        named = [{"kind": "direct_control", "record_id": "d" * 32,
                  "state": "unreadable"}]
        for number, control in enumerate(DIRECT):
            close = AsyncMock()

            async def probe():
                self.assertEqual(named, application.GOVERNANCE.readiness_state()[
                    "governance_storage"]["records"])
                self.assertIsNone(control.service)
                self.assertIsNone(application.GOVERNANCE.service)
                self.assertEqual(TASK, application.GOVERNANCE.storage_error)
                self.assertEqual(
                    [item for item in DIRECT if item is not control],
                    [item for item in DIRECT if item.service is not None])
                for name, arguments in (GOVERNED_WRITES[2], *direct_writes()):
                    answer = await self.tool(name, arguments)
                    self.assertEqual(TASK, answer["error_code"], name)
                self.assertEqual(200, (await self.page("/typed"))[0])
                close.assert_awaited_once_with()

            with self.subTest(control=number), patch.object(
                control, "configure", side_effect=LockStorageError("made up")
            ), patch.object(
                ChangeGovernanceService, "aclose_projection_rebuild", close
            ), patch.object(
                governance_runtime, "damaged_records", return_value=(named, False)
            ):
                await self.served(probe)


class DamagedControlRecordTests(_Served):
    """A direct control finds its damaged record itself, at every start, while
    a governed change that was sent 48 hours ago waits for its deadline."""

    def controls(self):
        """Each control with its real service and one real request."""

        async def reader(_entity_id):
            return helpers.OPAQUE_ONLY

        def build(module, cls, provider, authority, core, **more):
            clock = module.Clock()
            return cls(str(self.root), provider, authority(core), now=clock,
                       sleep=clock.sleep, **more), clock

        fan = _observing
        yield "fan", *build(
            fan, fan.FanService,
            fan.SlowFanTransport(fan.Clock(), 0).provider(fan.FanProvider),
            fan.FanCoreAuthority, fan.Core(), audit=fan.RecordingAudit()
        ), fan.FanRequest, fan.digest, {
            "entity_id": "fan.synthetic", "action": "turn_on", "percentage": 50}
        yield "power", *build(
            power, power.PowerService,
            power.PowerTransport().provider(power.PowerProvider),
            power.PowerCoreAuthority, power.Core()
        ), power.PowerRequest, power.digest, {
            "entity_id": "light.synthetic", "action": "turn_on"}
        yield "helper-value", *build(
            helpers, helpers.HelperService,
            helpers.HelperTransport().provider(helpers.HelperProvider),
            helpers.HelperCoreAuthority, helpers.SignedCore(),
            dependency_reader=reader
        ), helpers.HelperRequest, helpers.digest, {
            "entity_id": "input_boolean.synthetic", "action": "turn_on"}
        yield "device-configuration", *build(
            devices, devices.DeviceConfigurationService,
            devices.FakeHomeAssistant().gateway(),
            devices.DeviceConfigurationCoreAuthority, devices.SignedCore(),
            safety_trigger=None
        ), devices.DeviceConfigurationRequest, devices.digest, {
            "entity_id": devices.SELECT, "action": "select_option", "value": "on"}

    async def write_records(self):
        """One finished task per control. Returns its execution record."""

        records = {}
        for name, service, clock, make, digest, asked in self.controls():
            request = make(operation_id=(
                f"{int(clock().timestamp())}-{uuid.uuid4().hex}"), **asked)
            telemetry, token = _observing.begin_request("synthetic-hamcp879")
            setattr(telemetry, f"ordinary_{name.replace('-', '_')}_binding",
                    digest(request.model_dump()))
            try:
                receipt = await service.control(request)
            finally:
                _observing.end_request(token)
                await service.close()
            self.assertTrue(receipt["terminal"], (name, receipt))
            (records[name],) = (self.root / f"ordinary-{name}-v1").glob(
                "f3-operation-executions-v1/*.json")
        return records

    async def test_governed_changes_stay_as_they_are(self):
        await self.old_records()
        records = await self.write_records()
        self.assertEqual(4, len(records))
        await self.finished_and_sent(age_hours=48, create=self.reload)
        task = _one(self.root, f".{self.sent_task}.json")
        sent, rows = task.read_bytes(), self.lock_rows()
        self.assertGreater(len(rows), 1)

        async def probe():
            runtime = application.GOVERNANCE
            self.assertIsNone(runtime.service)
            self.assertEqual(TASK, runtime.storage_error)
            self.assertEqual(
                [("direct_control", record.stem)],
                [(item["kind"], item["record_id"]) for item in
                 runtime.readiness_state()["governance_storage"]["records"]])

        for name, record in records.items():
            good = record.read_bytes()
            _corrupt(record)
            for start in range(STARTS):
                with self.subTest(control=name, start=start + 1):
                    await self.served(probe)
                    self.assertEqual(sent, task.read_bytes())
                    self.assertEqual(rows, self.lock_rows())
                    self.assert_old_records_kept()
            record.write_bytes(good)

        # With every record as it was, the next start settles the old change.
        await self.assert_the_next_good_start_removes_them()
        self.assertEqual(
            "manual_review_required", json.loads(task.read_bytes())["state"])
        self.assertEqual([], self.lock_rows())


class BuiltThenRefusedServiceTests(_Served):
    """The service was built, then the strict pass met the damage."""

    async def test_no_background_job_keeps_the_retired_service(self):
        await self.finished_and_sent()
        closed, used = [], []
        close = ChangeGovernanceService.aclose_projection_rebuild
        configure = application.GOVERNANCE.configure

        def then_damaged(*args, **kwargs):
            """The start finds a damaged record before (HAMCP-777)."""
            configure(*args, **kwargs)
            _corrupt(_one(self.root, f"{self.sent_plan}.json"))

        async def closing(service):
            closed.append(service)
            await close(service)

        def using(service, *_args, **_kwargs):
            used.append(service)

        async def probe():
            self.assertEqual(1, len(closed))
            self.assertIsNone(closed[0]._projection_rebuild_job)
            self.assertIsNone(application.GOVERNANCE.service)
            await application._run_f3_recovery_pass("periodic")
            names = {task.get_name() for task in asyncio.all_tasks()}
            self.assertNotIn("governance-projection-rebuild", names)
            self.assertNotIn("approval-notification-worker", names)

        with patch.object(ChangeGovernanceService, "aclose_projection_rebuild",
                          closing), patch.object(
                application.GOVERNANCE, "configure", then_damaged), patch.object(
                ChangeGovernanceService, "start_historical_validation", using):
            await self.served(
                probe, approval_notification_service="notify.mobile_app_sample")
        self.assertEqual([], used)


class DirectControlRecoveryTests(unittest.IsolatedAsyncioTestCase):
    """The pass itself, with stand-ins for the four direct controls."""

    def setUp(self):
        # A server that ran before in this process stopped the shared workers.
        BULK_EXECUTOR.start()
        self.calls = []
        for number, runtime in enumerate(DIRECT):
            async def recover(number=number):
                self.calls.append(number)
                error = self.errors.get(number)
                if error is not None:
                    raise error

            self.errors = {}
            patcher = patch.object(
                runtime, "service", SimpleNamespace(recover_once=recover))
            patcher.start()
            self.addCleanup(patcher.stop)
        self.runtime = GovernanceRuntime()
        patcher = patch.object(application, "GOVERNANCE", self.runtime)
        patcher.start()
        self.addCleanup(patcher.stop)

    async def test_it_runs_in_the_mode_and_not_without_a_configuration(self):
        await application._run_f3_recovery_pass("startup", strict=True)
        self.assertEqual([], self.calls)
        self.runtime.restrict(TASK)
        await application._run_f3_recovery_pass("startup", strict=True)
        self.assertEqual([0, 1, 2, 3], self.calls)
        await application._run_f3_recovery_pass("periodic")
        self.assertEqual([0, 1, 2, 3] * 2, self.calls)

    async def test_a_damaged_control_does_not_hold_up_the_others(self):
        self.runtime.restrict(TASK)
        self.errors = {0: ExecutionRecordCorrupt("made up"),
                       2: LockRecordCorrupt("made up")}
        for trigger, strict in (("startup", True), ("periodic", False)):
            with self.subTest(trigger=trigger):
                self.calls.clear()
                await application._run_f3_recovery_pass(trigger, strict=strict)
                self.assertEqual([0, 1, 2, 3], self.calls)

    async def test_another_error_stops_the_start_only(self):
        self.runtime.restrict(TASK)
        self.errors = {1: RuntimeError("made-up other error")}
        with self.assertRaisesRegex(RuntimeError, "made-up other error"):
            await application._run_f3_recovery_pass("startup", strict=True)
        await application._run_f3_recovery_pass("periodic")

    async def test_the_health_of_a_damaged_control(self):
        control = SimpleNamespace(health=lambda: {"configured": True})
        self.assertEqual({"configured": True},
                         application._DirectControlHealth(control).health())
        for error, restricted in ((LockRecordCorrupt("made up"), False),
                                  (RuntimeError("made up"), True)):
            control.health = Mock(side_effect=error)
            self.runtime.storage_error = TASK if restricted else None
            with self.subTest(error=type(error).__name__), self.assertRaises(
                    type(error)):
                application._DirectControlHealth(control).health()
        control.health = Mock(side_effect=LockRecordCorrupt("made up"))
        self.assertEqual(
            {"configured": True, "status": "unavailable", "error_code": TASK},
            application._DirectControlHealth(control).health())

    async def test_the_first_reason_stays(self):
        self.runtime.service = first = self.service(None)
        self.runtime.restrict(PLAN, ChangePlanStorageError("made up"))
        self.runtime.restrict(TASK, LockStorageError("made up"))
        self.assertEqual(PLAN, self.runtime.storage_error)
        self.assertEqual("ChangePlanStorageError", self.runtime._error_type)
        await self.runtime.close_retired()
        await self.runtime.close_retired()
        first.aclose_projection_rebuild.assert_awaited_once_with()
        first.aclose_store_check.assert_awaited_once_with()

    async def test_the_start_logs_the_reason_once(self):
        self.runtime.restrict(TASK, ExecutionStorageError("made up"))
        with patch.object(governance_runtime, "log_event") as log:
            await application._run_f3_recovery_pass("startup", strict=True)
            await application._run_f3_recovery_pass("periodic")
        (call,) = log.call_args_list
        self.assertEqual(logging.ERROR, call.args[1])
        self.assertEqual("governance_storage_unavailable", call.args[2])
        self.assertEqual(
            {"error_code": TASK, "error_type": "ExecutionStorageError",
             "records": [], "records_truncated": False},
            call.kwargs["context"])

    def service(self, error):
        return SimpleNamespace(
            f3_runtime=SimpleNamespace(recover_once=AsyncMock(side_effect=error)),
            aclose_projection_rebuild=AsyncMock(),
            aclose_store_check=AsyncMock(),
        )

    async def test_only_the_start_enters_the_mode(self):
        error = ExecutionStorageError("made up")
        self.runtime.service = service = self.service(error)
        await application._run_f3_recovery_pass("periodic")
        self.assertIs(service, self.runtime.service)
        self.assertEqual([], self.calls)
        await application._run_f3_recovery_pass("startup", strict=True)
        self.assertIsNone(self.runtime.service)
        self.assertEqual(TASK, self.runtime.storage_error)
        service.aclose_projection_rebuild.assert_awaited_once_with()
        # Once in the pass that met the damage, once in the mode.
        self.assertEqual([0, 1, 2, 3] * 2, self.calls)

    def service_in_order(self):
        async def governed(_trigger):
            self.calls.append("governed")

        service = self.service(None)
        service.f3_runtime.recover_once = governed
        service.f3_runtime.readiness_state = lambda: {"execution_ready": True}

        def step(name):
            async def run(**_kwargs):
                self.calls.append(name)
            return run

        service.reconcile_execution_tasks = step("tasks")
        service.reconcile_operational_plans = step("plans")
        service.run_retention_cleanup = lambda: self.calls.append("clean-up")
        service.store_checked = True
        return service

    async def test_the_start_recovers_the_direct_controls_first(self):
        self.runtime.service = self.service_in_order()
        await application._run_f3_recovery_pass("startup", strict=True)
        self.assertEqual([0, 1, 2, 3, "governed", "tasks", "plans"], self.calls)
        self.calls.clear()
        await application._run_f3_recovery_pass("periodic")
        self.assertEqual(["governed", 0, 1, 2, 3, "tasks", "plans"], self.calls)

    def test_the_clean_up_needs_the_check_and_the_changes(self):
        """HAMCP-388: it follows the check of the stored records."""

        application._run_start_retention()
        self.runtime.service = service = self.service_in_order()
        service.store_checked = False
        application._run_start_retention()
        service.store_checked = True
        service.f3_runtime.readiness_state = lambda: {"execution_ready": False}
        application._run_start_retention()
        self.assertEqual([], self.calls)
        service.f3_runtime.readiness_state = lambda: {"execution_ready": True}
        application._run_start_retention()
        self.assertEqual(["clean-up"], self.calls)

    async def test_no_governed_recovery_after_a_damaged_direct_control(self):
        for number in range(4):
            self.calls.clear()
            self.errors = {number: ExecutionRecordCorrupt("made up")}
            runtime = GovernanceRuntime()
            runtime.service = self.service_in_order()
            with self.subTest(control=number), patch.object(
                application, "GOVERNANCE", runtime
            ):
                await application._run_f3_recovery_pass("startup", strict=True)
                self.assertEqual(TASK, runtime.storage_error)
                self.assertEqual(
                    [*range(number + 1), 0, 1, 2, 3], self.calls)

    async def test_a_damaged_direct_control_does_not_stop_the_periodic_pass(self):
        self.errors = {0: ExecutionRecordCorrupt("made up")}
        self.runtime.service = service = self.service_in_order()
        await application._run_f3_recovery_pass("periodic")
        self.assertIs(service, self.runtime.service)
        self.assertEqual(["governed", 0], self.calls)

    async def test_no_clean_up_after_a_late_damage(self):
        for step in ("reconcile_execution_tasks", "reconcile_operational_plans"):
            runtime = GovernanceRuntime()
            runtime.service = service = self.service_in_order()
            setattr(service, step, AsyncMock(
                side_effect=ChangePlanStorageError("made up")))
            with self.subTest(step=step), patch.object(
                application, "GOVERNANCE", runtime
            ):
                await application._run_f3_recovery_pass("startup", strict=True)
                self.assertTrue(runtime.restricted)
                application._run_start_retention()
                self.assertNotIn("clean-up", self.calls)


class ClosedListTests(unittest.TestCase):
    def test_only_the_named_errors_have_a_code(self):
        for error, code in (
            (ChangePlanStorageError("x"), PLAN),
            (ExecutionTaskStorageError("x"), TASK),
            (ExecutionStorageError("x"), TASK),
            (ExecutionRecordCorrupt("x"), TASK),
            (UnrecordedLockAuthorityError("x"), TASK),
            (LockStorageError("x"), TASK),
            (LockRecordCorrupt("x"), TASK),
            (GovernanceError(ErrorCode.CHANGE_PLAN_STORAGE_ERROR), PLAN),
            (GovernanceError(ErrorCode.EXECUTION_TASK_STORAGE_ERROR), TASK),
            (GovernanceError(ErrorCode.CHANGE_PLAN_NOT_FOUND), None),
            (DuplicateExecutionActive("x"), None),
            (BlindRedispatchProhibited("x"), None),
            (ExecutionClaimLost("x"), None),
            (LockConflict(("home_assistant:core",)), None),
            (RuntimeError("x"), None),
            (OSError("x"), None),
            (ValueError("x"), None),
        ):
            with self.subTest(error=type(error).__name__, code=code):
                self.assertEqual(code, storage_refusal_code(error))


class ConfigureTests(unittest.TestCase):
    """What one start leaves behind when a store cannot be opened."""

    def configure(self, runtime, error, records=()):
        with tempfile.TemporaryDirectory() as root, patch.object(
            governance_runtime, "ChangePlanRepository", side_effect=error
        ), patch.object(governance_runtime, "damaged_records",
                        return_value=(list(records), False)):
            runtime.configure(
                dataclasses.replace(settings(), governance_path=root), None, None)

    def test_another_error_stops_the_start(self):
        runtime = GovernanceRuntime()
        with self.assertRaisesRegex(RuntimeError, "made-up other error"):
            self.configure(runtime, RuntimeError("made-up other error"))
        self.assertIs(False, runtime.restricted)

    def test_a_new_start_forgets_the_records_of_the_last_one(self):
        runtime = GovernanceRuntime()
        named = {"kind": "change_plan", "record_id": "a" * 32,
                 "state": "unreadable"}
        self.configure(runtime, ChangePlanStorageError("made up"), [named])
        readiness = runtime.readiness_state()
        self.assertIs(False, readiness["execution_ready"])
        self.assertIs(True, readiness["request_ready"])
        self.assertEqual([named], readiness["governance_storage"]["records"])
        with self.assertRaises(RuntimeError):
            self.configure(runtime, RuntimeError("made-up other error"))
        self.assertEqual([], runtime._records)


class DamagedRecordScanTests(unittest.TestCase):
    """What health names: kind and id only, bounded, and nothing is written."""

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)

    def write(self, name, text="{}"):
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
        return path

    def test_every_kind_is_named_once(self):
        ids = [f"{number:032x}" for number in range(8)]
        step = "e" * 64
        self.write(f"{ids[0]}.json", "{")
        self.write(f"operational-administration-v3/{ids[1]}.json", "[]")
        self.write(f"execution-tasks-v1/{ids[7]}.{ids[2]}.json", "")
        self.write(f"f3-child-execution-v1/{ids[3]}.manifest.json", "{")
        self.write(f"f3-child-execution-v1/{step}.child.json", "{")
        self.write(f"ordinary-fan-v1/{ids[4]}.json", "{")
        self.write("f3-operation-locks-v1/state.json", "{")
        self.write(f"quarantine/{ids[5]}.123.corrupt")
        self.write(f"execution-tasks-v1/quarantine/{ids[6]}.124.corrupt")
        self.write(f"{ids[6]}.json")
        self.write("not-an-id.json", "{")
        self.write("quarantine/not-an-id.125.corrupt")
        self.write("quarantine/126.corrupt")
        before = _files(self.root)
        records, truncated = damaged_records(self.root)
        self.assertIs(False, truncated)
        self.assertEqual(
            {("lock_store", None, "unreadable"),
             ("change_plan", ids[0], "unreadable"),
             ("change_plan", ids[1], "unreadable"),
             ("execution_task", ids[2], "unreadable"),
             ("execution_manifest", ids[3], "unreadable"),
             ("execution_child", step, "unreadable"),
             ("direct_control", ids[4], "unreadable"),
             ("change_plan", ids[5], "quarantined"),
             ("execution_task", ids[6], "quarantined")},
            {(item["kind"], item["record_id"], item["state"]) for item in records})
        self.assertEqual(9, len(records))
        self.assertEqual(before, _files(self.root))

    def test_the_answer_the_files_and_the_bytes_are_bounded(self):
        for number in range(12):
            self.write(f"{number:032x}.json", "{")
        read = governance_runtime._unreadable
        with patch.object(governance_runtime, "_unreadable", side_effect=read) as reads:
            records, truncated = damaged_records(self.root)
        self.assertEqual((10, True), (len(records), truncated))
        self.assertEqual(11, reads.call_count)
        for name, limit in (("MAX_SCANNED_FILES", 3), ("MAX_SCANNED_BYTES", 3)):
            with self.subTest(limit=name), patch.object(
                    governance_runtime, name, limit):
                records, truncated = damaged_records(self.root)
                self.assertEqual((3, True), (len(records), truncated))

    def test_the_newest_quarantine_copies_are_named_first(self):
        for number in range(12):
            self.write(f"quarantine/{number:032x}.{1000 + number}.corrupt")
        records, truncated = damaged_records(self.root)
        self.assertIs(True, truncated)
        self.assertEqual([f"{number:032x}" for number in range(11, 1, -1)],
                         [item["record_id"] for item in records])
        with patch.object(governance_runtime, "MAX_SCANNED_FILES", 5):
            records, truncated = damaged_records(self.root)
        self.assertEqual((5, True), (len(records), truncated))

    def test_a_folder_is_not_read_and_a_file_that_went_away_is_not_damaged(self):
        (self.root / f"{1:032x}.json").mkdir()
        with patch.object(Path, "read_bytes", side_effect=AssertionError("read")):
            records, truncated = damaged_records(self.root)
        self.assertEqual(
            ([{"kind": "change_plan", "record_id": f"{1:032x}",
               "state": "unreadable"}], False), (records, truncated))
        self.write(f"execution-tasks-v1/{2:032x}.json")
        with patch.object(Path, "read_bytes", side_effect=FileNotFoundError):
            self.assertEqual((records, False), damaged_records(self.root))

    def test_a_link_is_not_followed(self):
        target = self.root / "target"
        target.write_text("[" * 1000, encoding="utf-8")
        (self.root / f"{1:032x}.json").symlink_to(target)
        with patch.object(Path, "read_bytes", side_effect=AssertionError("read")), \
                patch.object(governance_runtime, "MAX_SCANNED_BYTES", 10):
            records, truncated = damaged_records(self.root)
        self.assertEqual(
            ([{"kind": "change_plan", "record_id": f"{1:032x}",
               "state": "unreadable"}], False), (records, truncated))

    def test_a_folder_that_cannot_be_listed_may_hide_a_record(self):
        operational = self.root / "operational-administration-v3"
        tasks = self.root / "execution-tasks-v1"
        folders = [
            self.root, operational, tasks, self.root / "f3-child-execution-v1",
            self.root / "quarantine", operational / "quarantine",
            tasks / "quarantine"]
        for store in governance_runtime._DIRECT_CONTROL_STORES:
            folders += [self.root / store,
                        self.root / store / "f3-operation-executions-v1"]
        for folder in folders:
            folder.mkdir(parents=True, exist_ok=True)
        self.write("f3-operation-locks-v1/state.json", "{")
        lock_store = [{"kind": "lock_store", "record_id": None,
                       "state": "unreadable"}]
        self.assertEqual((lock_store, False), damaged_records(self.root))
        for folder in folders:
            for how in (OPENING, MIDDLE, GONE):
                with self.subTest(folder=folder.relative_to(self.root), how=how):
                    failed = FailedListing(folder, how)
                    with patch.object(os, "scandir", failed):
                        answer = damaged_records(self.root)
                    self.assertTrue(failed.failed)
                    # A folder that is not there hides nothing.
                    self.assertEqual((lock_store, how != GONE), answer)

    def test_a_file_that_cannot_be_looked_at_may_be_damaged(self):
        path = self.write(f"{1:032x}.json")
        lstat = Path.lstat
        for number, hidden in ((errno.EIO, True), (errno.ENOENT, False)):
            def look(item, number=number):
                if item == path:
                    raise OSError(number, os.strerror(number))
                return lstat(item)

            with self.subTest(number=number), patch.object(Path, "lstat", look):
                self.assertEqual(([], hidden), damaged_records(self.root))

    def test_a_scan_that_fails_says_so(self):
        runtime = GovernanceRuntime()
        runtime.find_damaged_records()
        runtime.restrict(PLAN)
        runtime._root = str(self.root)
        with patch.object(governance_runtime, "damaged_records",
                          side_effect=OSError("made up")):
            runtime.find_damaged_records()
        fault = runtime.readiness_state()["governance_storage"]
        self.assertEqual(([], True), (fault["records"], fault["records_truncated"]))


def tearDownModule():
    application.GOVERNANCE.service = application.GOVERNANCE.storage_error = None
    for control in DIRECT:
        control.service = None
        control.__dict__.pop("require", None)
    # create_application installs process-wide redaction and secret sets.
    from ha_mcp_engineering import secret_set

    secret_set.reset()


if __name__ == "__main__":
    unittest.main()
