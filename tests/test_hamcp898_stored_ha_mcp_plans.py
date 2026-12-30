"""HAMCP-898 (2.21.0 H3): stored plans that name ha-mcp as their provider.

The fixtures under ``tests/fixtures/hamcp898_ha_mcp_plans`` were written by the
exact v2.4.2-beta.10 (2026-11-18) and v2.4.2-beta.19 (2026-12-06) code: the five
operations that once went through ha-mcp, each approved, stopped before its send
(``unsent``), stopped after its send (``sent``) and finished (``done``). Nothing
can send or read through ha-mcp any more, so current code must:

- load and list every one of them, with its hash unchanged;
- refuse an approved one with a closed reason, before any store changes;
- end an unsent one as "not sent", with its locks free;
- never send, and never read for, a sent one: manual review, and its locks end.

``policy_drift`` is the HAMCP-863 shape: a plan written before 2026-11-19 whose
stored policy decision differs from today's. It names no ha-mcp provider.
All data is synthetic.
"""

from __future__ import annotations

from datetime import datetime
import hashlib
import json
from pathlib import Path
import shutil
import sys
import unittest
from unittest.mock import patch


ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "hass_mcp_engineering_beta"), str(ROOT)]

from ha_mcp_engineering.errors import ErrorCode, GovernanceError  # noqa: E402
from ha_mcp_engineering.f3_dashboard.constants import (  # noqa: E402
    PRE_NATIVE_DASHBOARD_PROVIDER,
)
from ha_mcp_engineering.governance.runtime import GovernanceRuntime  # noqa: E402
from ha_mcp_engineering.governance.task_models import (  # noqa: E402
    TERMINAL_TASK_STATES,
)
# The module, not its classes, so its own tests are not collected here.
from tests import test_f3_runtime_integration as f3  # noqa: E402


FIXTURES = ROOT / "tests" / "fixtures" / "hamcp898_ha_mcp_plans"
GENERATOR = ROOT / "scripts" / "generate_hamcp898_ha_mcp_plan_fixture.py"
SOURCES = {
    "beta10": ("v2.4.2-beta.10", "6449c7b385bbef0ede399ef3b3a334dfd26fea76"),
    "beta19": ("v2.4.2-beta.19", "cb8e6d9f4a542cbdc5f8abf73627b2fe7a3adb0c"),
}
OPERATIONS = {
    "reload": "upstream_operational_lifecycle",
    "core_restart": "upstream_operational_lifecycle",
    "addon_restart": "upstream_operational_lifecycle",
    "full_backup": "upstream_operational_backup",
    "dashboard_save": "upstream_dashboard",
}
TIMED = tuple(name for name in OPERATIONS if name != "dashboard_save")
STATES = ("approved", "unsent", "sent", "done")
DAY = 24 * 60 * 60


def provenance(version: str) -> dict:
    return json.loads(
        (FIXTURES / version / "provenance.json").read_text(encoding="utf-8")
    )


RECORDS = {version: provenance(version)["records"] for version in SOURCES}


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def reason(operation: str) -> str:
    return (
        "dashboard_plan_predates_native_save"
        if operation == "dashboard_save"
        else "operational_plan_predates_native_provider"
    )


class NoContact:
    """A gateway on which every call, read or send, is recorded and fails."""

    def __init__(self) -> None:
        self.calls: list[str] = []

    def __getattr__(self, name: str):
        if name.startswith("__"):
            raise AttributeError(name)

        async def call(*_args, **_kwargs):
            self.calls.append(name)
            raise AssertionError(f"provider contact: {name}")

        return call


class CoreRestarting:
    """Core inside an open restart window: nothing of it can be read."""

    def __init__(self, since: datetime) -> None:
        self.since = since

    def health_projection(self) -> dict:
        return {
            "recovery": {
                "recovery_state": "retrying",
                "retired_at": self.since.isoformat(),
                "last_restored_at": None,
            }
        }

    def route_status(self, _requirements) -> dict:
        return {"available": False}


class FixtureProvenanceTests(unittest.TestCase):
    def test_fixture_bytes_match_the_shipped_writers(self):
        for version, (tag, commit) in SOURCES.items():
            with self.subTest(version=version):
                data = provenance(version)
                self.assertEqual(data["source"]["tag"], tag)
                self.assertEqual(data["source"]["commit"], commit)
                self.assertEqual(data["generator_sha256"], _sha256(GENERATOR))
                recorded = {}
                for operation, record in data["records"].items():
                    for name, digest in record["files"].items():
                        recorded[f"{operation}/{name}"] = digest
                root = FIXTURES / version
                on_disk = {
                    path.relative_to(root).as_posix(): _sha256(path)
                    for path in root.rglob("*")
                    if path.is_file() and path.name != "provenance.json"
                }
                self.assertEqual(on_disk, recorded)

    def test_every_operation_and_state_is_covered(self):
        for version, records in RECORDS.items():
            for operation, provider in OPERATIONS.items():
                with self.subTest(version=version, operation=operation):
                    self.assertEqual(records[operation]["provider"], provider)
                    self.assertEqual(set(records[operation]["states"]), set(STATES))
        self.assertEqual(set(RECORDS["beta10"]), set(OPERATIONS) | {"policy_drift"})
        self.assertEqual(set(RECORDS["beta19"]), set(OPERATIONS))


class Stopped(BaseException):
    """The process ends here; no handler of the runtime may catch it."""


class Store:
    """The current runtime over a verbatim copy of one shipped store."""

    def __init__(self, case, version: str, operation: str, state: str) -> None:
        self.case = case
        self.version = version
        self.record = RECORDS[version][operation]
        self.root = Path(case.temp.name)
        self.source = FIXTURES / version / operation / state / "plans"
        self.clock = case.clock
        self.contacts = NoContact()
        self.reset()

    def reset(self) -> None:
        """The shipped store as it was written, and a process start."""

        shutil.rmtree(self.root / "plans")
        (self.root / "stored-audit.jsonl").unlink(missing_ok=True)
        shutil.copytree(self.source, self.root / "plans")
        self.clock.value = datetime.fromisoformat(self.record["clock"])
        self.start()

    def start(self) -> None:
        """A process start: new objects over the same files."""

        self.service = f3.ChangeGovernanceService(
            f3.ChangePlanRepository(self.root / "plans"),
            f3.LegacyGateway(),
            f3.AuditLogger(str(self.root / "stored-audit.jsonl"), "synthetic"),
            now=self.clock,
            operational_gateway=self.contacts,
            lifecycle_gateway=self.contacts,
        )
        self.runtime = f3.F3RuntimeIntegration(
            service=self.service,
            storage_root=str(self.root / "plans"),
            configuration_gateway=f3._UnusedExactConfigurationGateway(),
            backup_gateway=self.contacts,
            lifecycle_gateway=self.contacts,
            retention_days=90,
        )
        self.service.f3_runtime = self.runtime

    async def begin(self) -> None:
        """The recovery pass every process runs before it takes a request."""

        await self.runtime.recover_once("startup")

    async def restart(self) -> None:
        self.start()
        await self.begin()

    async def sweep(self, seconds: int = 0) -> None:
        self.clock.advance(seconds=seconds)
        await self.runtime.recover_once("periodic")

    async def apply(self):
        return await self.service.apply(
            self.record["plan_id"], self.record["plan_hash"]
        )

    def child(self):
        return self.runtime.children.get(self.record["child_id"])

    def seconds_to_deadline(self) -> int:
        """Until the evidence deadline of the send that was recorded."""

        intent = self.child().dispatch_intent
        deadline = datetime.fromisoformat(intent["evidence_deadline"])
        return int((deadline - self.clock.value).total_seconds())

    def task(self) -> dict:
        return self.service.get_execution_task(self.record["task_id"])

    def core_restarts(self) -> None:
        """Open a Core restart window that stays open."""

        self.runtime.core_runtime = CoreRestarting(self.clock.value)

    def locks(self) -> list[str]:
        return sorted(item.key for item in self.runtime.locks.records())

    def files(self) -> dict[str, str]:
        return {
            path.relative_to(self.root).as_posix(): _sha256(path)
            for path in (self.root / "plans").rglob("*")
            if path.is_file()
        }


class HealthWithoutTheServiceTests(unittest.TestCase):
    def test_health_says_retired_while_governance_is_not_running(self):
        operational = GovernanceRuntime().health_summary()[
            "operational_administration"
        ]
        self.assertEqual(operational["lifecycle_provider"], {"status": "retired"})


class StoredHaMcpPlanCase(unittest.IsolatedAsyncioTestCase):
    async def each(self, states, body, *, begin: bool = True) -> None:
        """Run ``body`` on every shipped store; no run may contact a provider."""

        for version in SOURCES:
            for operation in OPERATIONS:
                for state in states:
                    with self.subTest(version=version, operation=operation, state=state):
                        case = f3.F3OperationalActivationTests()
                        await case.asyncSetUp()
                        try:
                            store = Store(case, version, operation, state)
                            if begin:
                                await store.begin()
                            await body(operation, state, store)
                            self.assertEqual(store.contacts.calls, [])
                        finally:
                            await case.asyncTearDown()

    async def assert_refused(self, operation: str, store: Store) -> None:
        with self.assertRaises(GovernanceError) as caught:
            await store.apply()
        self.assertEqual(
            caught.exception.code, ErrorCode.OPERATIONAL_PROVIDER_UNAVAILABLE
        )
        self.assertEqual(caught.exception.details.get("reason"), reason(operation))
        self.assertEqual(
            caught.exception.details.get("resource_id"), store.record["plan_id"]
        )
        # Its provider is gone: the same call can never succeed later.
        self.assertFalse(caught.exception.retryable)


class StoredHaMcpPlanTests(StoredHaMcpPlanCase):
    async def test_every_stored_plan_still_loads_and_lists(self):
        self.assertEqual(
            OPERATIONS["dashboard_save"], PRE_NATIVE_DASHBOARD_PROVIDER
        )

        async def body(operation, state, store):
            before = store.files()
            view = store.service.get_plan(store.record["plan_id"])
            self.assertEqual(view["plan_hash"], store.record["plan_hash"])
            stored = store.service.repository.get(store.record["plan_id"])
            self.assertEqual(stored.operational.provider, OPERATIONS[operation])
            listed = store.service.list_plans(limit=10)
            self.assertIn(store.record["plan_id"], json.dumps(listed))
            if state != "approved":
                self.assertEqual(store.task()["task_id"], store.record["task_id"])
            self.assertEqual(store.files(), before)

        await self.each(STATES, body)

    async def test_an_approved_plan_is_refused_before_any_store_changes(self):
        async def body(operation, _state, store):
            await store.sweep()
            before = store.files()
            await self.assert_refused(operation, store)
            self.assertEqual(store.files(), before)
            self.assertIsNone(
                store.service.task_repository.get_for_plan(store.record["plan_id"])
            )
            self.assertEqual(store.locks(), [])
            self.assertTrue(store.runtime.readiness_state()["execution_ready"])

        await self.each(("approved",), body)

    async def test_an_approved_plan_is_refused_on_the_paths_before_the_runtime(self):
        async def body(operation, _state, store):
            await store.sweep()
            before = store.files()
            with self.assertRaises(GovernanceError) as caught:
                store.service.approve(
                    store.record["plan_id"], store.record["plan_hash"]
                )
            self.assertEqual(
                caught.exception.code, ErrorCode.OPERATIONAL_PROVIDER_UNAVAILABLE
            )
            self.assertEqual(
                caught.exception.details,
                {"resource_id": store.record["plan_id"], "reason": reason(operation)},
            )
            self.assertFalse(caught.exception.retryable)
            self.assertEqual(store.files(), before)
            # A service without the execution runtime takes its own apply path.
            store.service.f3_runtime = None
            await self.assert_refused(operation, store)

        await self.each(("approved",), body)

    async def test_an_open_plan_is_refused_by_name_before_any_other_check(self):
        # Neither Core's state nor a running send window may name another reason.
        other = GovernanceError(ErrorCode.PROVIDER_UNAVAILABLE)

        async def body(operation, _state, store):
            before = store.files()
            with (
                patch.object(
                    store.runtime, "_refuse_unadmitted_entry", side_effect=other
                ),
                patch.object(
                    store.runtime, "_refuse_core_recovery_window", side_effect=other
                ),
                patch.object(
                    store.runtime, "_refuse_sent_reapply_in_window", side_effect=other
                ),
            ):
                await self.assert_refused(operation, store)
            self.assertEqual(store.files(), before)

        # The start-up pass ends an unsent plan; a sent one stays open.
        await self.each(("sent",), body)

    async def test_a_wrong_hash_is_still_named_as_a_wrong_hash(self):
        async def body(_operation, _state, store):
            with self.assertRaises(GovernanceError) as caught:
                await store.service.apply(store.record["plan_id"], "0" * 64)
            self.assertEqual(
                caught.exception.code, ErrorCode.APPROVAL_HASH_MISMATCH
            )

        await self.each(("unsent", "done"), body)

    async def test_a_finished_plan_still_returns_its_result(self):
        async def body(_operation, _state, store):
            result = await store.apply()
            self.assertEqual(result["task_state"], "succeeded_verified")
            self.assertFalse(result["redispatch_performed"])

        await self.each(("done",), body)

    async def test_an_unsent_plan_ends_not_sent_with_free_locks(self):
        async def body(operation, _state, store):
            if not store.child().terminal:
                # Its claim is still live; a second apply cannot send either.
                self.assertGreaterEqual(len(store.locks()), 2)
                await self.assert_refused(operation, store)
                waits = []
                for seconds in (0, 30):
                    await store.sweep(seconds)
                    row = store.runtime.children.runtime(store.record["child_id"])
                    waits.append(
                        (row["reconciliation_result"], row["backoff_seconds"])
                    )
                # Looked at, and left alone for 30 and then 60 seconds.
                self.assertEqual(
                    waits, [("observation_pending", 30), ("observation_pending", 60)]
                )
                await store.sweep(1900)
            child = store.child()
            self.assertTrue(child.terminal)
            self.assertEqual(child.normalized_outcome, "preflight_rejected")
            self.assertEqual(child.dispatch_count, 0)
            self.assertIsNone(child.dispatch_intent)
            self.assertIn("provider_not_admitted", json.dumps(child.to_dict()))
            self.assertEqual(store.locks(), [])
            task = store.task()
            self.assertEqual(task["state"], "failed_pre_dispatch")
            # The same after a process restart: ended stays ended.
            await store.restart()
            self.assertEqual(store.locks(), [])
            with self.assertRaises(GovernanceError) as caught:
                await store.apply()
            self.assertEqual(
                caught.exception.code, ErrorCode.DUPLICATE_APPLY_ATTEMPT
            )

        await self.each(("unsent",), body)

    async def test_an_unsent_plan_ends_in_the_first_start_after_the_update(self):
        async def body(_operation, _state, store):
            store.clock.advance(seconds=1900)
            await store.restart()
            self.assertEqual(store.child().normalized_outcome, "preflight_rejected")
            self.assertEqual(store.locks(), [])

        await self.each(("unsent",), body, begin=False)

    async def test_a_sent_plan_goes_to_review_and_its_locks_end(self):
        async def body(operation, _state, store):
            await self.assert_refused(operation, store)
            await store.sweep(store.seconds_to_deadline() - 1)
            self.assertFalse(store.child().terminal)
            await store.sweep(301)
            child = store.child()
            self.assertTrue(child.terminal)
            self.assertEqual(child.normalized_outcome, "manual_review_required")
            self.assertEqual(child.dispatch_count, 1)
            self.assertEqual(store.task()["state"], "manual_review_required")
            await store.sweep(301)
            # The five timed operations keep the target until 24 hours after
            # the send. A full backup's evidence deadline is that same moment.
            if operation not in ("dashboard_save", "full_backup"):
                self.assertTrue(store.locks())
                self.assertTrue(
                    all(r.conflict_hold for r in store.runtime.locks.records())
                )
                await store.sweep(DAY)
                await store.sweep(301)
            self.assertEqual(store.locks(), [])
            with self.assertRaises(GovernanceError) as caught:
                await store.apply()
            self.assertEqual(
                caught.exception.code, ErrorCode.DUPLICATE_APPLY_ATTEMPT
            )
            self.assertEqual(store.child().dispatch_count, 1)

        await self.each(("sent",), body)

    async def test_a_sent_plan_is_not_settled_before_its_evidence_deadline(self):
        # Recovery looks at these two while they wait; the other three are
        # not looked at before their deadline.
        looked_at = {"core_restart", "dashboard_save"}

        async def body(operation, _state, store):
            locks = store.locks()
            # Looked at once, then left alone for 30, 60 and 120 seconds.
            waits = []
            for seconds in (1, 1, 30, 60):
                await store.sweep(seconds)
                row = store.runtime.children.runtime(store.record["child_id"])
                self.assertEqual(
                    row["reconciliation_result"],
                    "observation_pending" if operation in looked_at else None,
                )
                waits.append(row["backoff_seconds"])
            self.assertEqual(
                waits, [30, 30, 60, 120] if operation in looked_at else [0] * 4
            )
            self.assertFalse(store.child().terminal)
            self.assertEqual(store.locks(), locks)
            self.assertTrue(store.runtime.readiness_state()["execution_ready"])

        await self.each(("sent",), body)

    async def test_a_stop_while_a_sent_plan_is_settled_is_finished_later(self):
        # Every step after the settlement began; the next process start and
        # the passes after it reach the same end, with nothing sent or read.
        steps = (
            ("children", "settle_unread_child"),
            ("runtime", "_finish_hold"),
            ("runtime", "_finish_terminal_parent_child_cleanup"),
            ("runtime", "_project"),
        )
        reached = set()

        async def body(operation, _state, store):
            files = store.files()
            for owner, step in steps:
                store.reset()
                self.assertEqual(
                    store.files(), files, "every step starts from the same store"
                )
                store.clock.advance(seconds=store.seconds_to_deadline() + 1)
                target = (
                    store.runtime.children if owner == "children" else store.runtime
                )
                with patch.object(target, step, side_effect=Stopped):
                    try:
                        await store.begin()
                    except Stopped:
                        reached.add((operation, step))
                locks = store.locks()
                if (operation, step) in reached:
                    self.assertTrue(locks, "a stop never frees a lock by itself")
                await store.restart()
                await store.sweep(301)
                child = store.child()
                self.assertEqual(
                    child.normalized_outcome, "manual_review_required", step
                )
                self.assertEqual(child.dispatch_count, 1)
                self.assertEqual(store.task()["state"], "manual_review_required")
                await store.sweep(DAY)
                await store.sweep(301)
                self.assertEqual(store.locks(), [], step)

        await self.each(("sent",), body, begin=False)
        both = {(op, step) for op in OPERATIONS for step in ("settle_unread_child", "_project")}
        self.assertEqual(both - reached, set())
        self.assertIn(("dashboard_save", "_finish_terminal_parent_child_cleanup"), reached)
        self.assertIn(("core_restart", "_finish_hold"), reached)

    async def test_a_sent_plan_whose_task_has_ended_is_settled_as_well(self):
        # Beta versions ended such a task by their generic sweep and left the
        # child open.
        async def body(operation, _state, store):
            # The stored send was published to the task before that sweep.
            store.runtime._project(
                store.service._load_for_projection(store.record["plan_id"]),
                store.service._load_task(store.record["task_id"]),
            )
            with patch.object(
                store.service,
                "_f3_owns_post_dispatch_reconciliation",
                return_value=False,
            ):
                await store.service.reconcile_execution_tasks(trigger="periodic")
            ended = store.task()["state"]
            self.assertIn(ended, {state.value for state in TERMINAL_TASK_STATES})
            self.assertFalse(store.child().terminal)
            await store.restart()
            self.assertFalse(store.child().terminal)
            self.assertTrue(store.locks())
            await store.sweep(store.seconds_to_deadline() + 1)
            await store.sweep(301)
            child = store.child()
            self.assertEqual(child.normalized_outcome, "manual_review_required")
            self.assertEqual(child.dispatch_count, 1)
            self.assertEqual(store.task()["state"], ended)
            if operation in ("dashboard_save", "full_backup"):
                self.assertEqual(store.locks(), [])
            else:
                self.assertTrue(store.locks())
                self.assertTrue(
                    all(r.conflict_hold for r in store.runtime.locks.records())
                )
            await store.sweep(DAY)
            await store.sweep(301)
            self.assertEqual(store.locks(), [])

        await self.each(("sent",), body, begin=False)


class CoreRestartWindowTests(StoredHaMcpPlanCase):
    """A Core restart window holds back a read. These plans are never read.

    So the window may neither keep their locks nor answer for them.
    """

    async def test_the_window_does_not_keep_an_overdue_sent_plan_open(self):
        async def body(operation, _state, store):
            store.core_restarts()
            locks = store.locks()
            await store.sweep(1)
            await store.sweep(store.seconds_to_deadline() - 1)
            self.assertFalse(store.child().terminal)
            self.assertEqual(store.locks(), locks)
            await store.sweep(301)
            self.assertEqual(
                store.child().normalized_outcome, "manual_review_required"
            )
            self.assertEqual(store.child().dispatch_count, 1)
            self.assertEqual(store.task()["state"], "manual_review_required")
            await store.sweep(301)
            if operation in ("dashboard_save", "full_backup"):
                self.assertEqual(store.locks(), [])
            else:
                self.assertTrue(
                    all(r.conflict_hold for r in store.runtime.locks.records())
                )
            # The window was open all the time.
            self.assertTrue(store.runtime._core_is_away(
                store.runtime.children.declaration(store.record["child_id"])
            ))

        await self.each(("sent",), body)

    async def test_the_window_changes_nothing_before_the_deadline(self):
        # The same looks, waits and cursor as without a window.
        async def body(_operation, _state, store):
            seen = []
            for window in (False, True):
                store.reset()
                await store.begin()
                if window:
                    store.core_restarts()
                steps = []
                for seconds in (1, 1, 30, 60):
                    await store.sweep(seconds)
                    row = store.runtime.children.runtime(store.record["child_id"])
                    steps.append((
                        row["reconciliation_result"],
                        row["backoff_seconds"],
                        store.child().terminal,
                        store.locks(),
                        store.runtime.children.active_recovery_cursor(),
                        store.runtime.children.active_recovery_checkpoint(),
                    ))
                seen.append(steps)
            self.assertEqual(seen[1], seen[0])
            self.assertEqual(
                seen[1][-1][4]["public_task_id"], store.record["task_id"]
            )
            self.assertTrue(seen[1][-1][3])

        await self.each(("sent",), body)

    async def test_an_unreadable_plan_waits_and_does_not_stop_the_pass(self):
        # Two shipped stores in one: the save of each version, one of them
        # overdue and one whose plan file is lost. A damaged file is another
        # case: it stops the pass earlier, in _publish_recorded_intents.
        versions = tuple(SOURCES)
        for overdue, lost in (versions, versions[::-1]):
            with self.subTest(overdue=overdue, lost=lost):
                case = f3.F3OperationalActivationTests()
                await case.asyncSetUp()
                try:
                    store = Store(case, overdue, "dashboard_save", "sent")
                    other = RECORDS[lost]["dashboard_save"]
                    plans = store.root / "plans"
                    source = FIXTURES / lost / "dashboard_save/sent/plans"
                    for path in source.rglob("*.json"):
                        # One store has one lock file: that of the overdue save.
                        if path.name != "state.json":
                            shutil.copyfile(path, plans / path.relative_to(source))
                    await store.begin()
                    store.core_restarts()
                    (
                        plans
                        / "operational-administration-v3"
                        / f"{other['plan_id']}.json"
                    ).unlink()
                    store.start()
                    store.core_restarts()
                    children = store.runtime.children
                    before = children.get(other["child_id"]).to_dict()
                    await store.sweep(store.seconds_to_deadline() + 1)
                    await store.sweep(301)
                    self.assertEqual(
                        store.child().normalized_outcome, "manual_review_required"
                    )
                    self.assertEqual(store.locks(), [])
                    # The other was not tried, and is not passed either.
                    self.assertEqual(
                        children.get(other["child_id"]).to_dict(), before
                    )
                    declaration = children.declaration(other["child_id"])
                    now = store.clock.value
                    self.assertTrue(store.runtime._waits_for_core(
                        declaration, children.get(other["child_id"]), now=now
                    ))
                    self.assertFalse(
                        store.runtime._still_waits(declaration, now=now)
                    )
                    self.assertEqual(store.runtime._readiness_faults, {})
                    self.assertEqual(store.contacts.calls, [])
                finally:
                    await case.asyncTearDown()

    async def test_a_manual_read_is_refused_by_name_and_not_for_a_retry(self):
        async def body(operation, _state, store):
            store.core_restarts()
            children = store.runtime.children
            child_id = store.record["child_id"]
            row = children.runtime(child_id)
            before = store.files()
            for action in ("rerun_observation", "rerun_verification"):
                with self.assertRaises(GovernanceError) as caught:
                    await store.runtime.reconcile_child(
                        child_id=child_id,
                        action=action,
                        record_generation=row["record_generation"],
                        prepared_hash=children.declaration(child_id)[
                            "prepared_operation_hash"
                        ],
                        hold_generation_binding=",".join(
                            f"{item['key']}:{item['generation']}"
                            for item in row["selective_hold_tokens"]
                        ),
                        authorized_principal="home_assistant_admin_ingress:synthetic",
                    )
                self.assertEqual(
                    caught.exception.code,
                    ErrorCode.OPERATIONAL_PROVIDER_UNAVAILABLE,
                )
                self.assertEqual(
                    caught.exception.details.get("reason"), reason(operation)
                )
                self.assertFalse(caught.exception.retryable)
            self.assertEqual(store.files(), before)

        await self.each(("sent",), body)


class OtherRefusalTests(unittest.IsolatedAsyncioTestCase):
    async def test_the_same_code_without_a_retired_provider_can_be_retried(self):
        case = f3.F3OperationalActivationTests()
        await case.asyncSetUp()
        self.addAsyncCleanup(case.asyncTearDown)
        store = Store(case, "beta19", "dashboard_save", "approved")
        plan = store.service.repository.get(store.record["plan_id"])
        # The same place in the runtime, but the plan carries no identity; and
        # a service without the client that an option change needs.
        plan.operational.baseline.pop("dashboard_operational_identity")
        with self.assertRaises(GovernanceError) as no_identity:
            store.runtime._dashboard_provider_identity(plan)
        with self.assertRaises(GovernanceError) as no_client:
            await store.service._input_select_planning_read("input_select.sample")
        for caught in (no_identity, no_client):
            self.assertEqual(
                caught.exception.code, ErrorCode.OPERATIONAL_PROVIDER_UNAVAILABLE
            )
            self.assertTrue(caught.exception.retryable)


class DriftedPolicyPlanTests(unittest.IsolatedAsyncioTestCase):
    """HAMCP-863: written before 2026-11-19, loads, and stays refused."""

    async def test_the_drifted_plan_loads_and_is_refused_by_policy(self):
        case = f3.F3OperationalActivationTests()
        await case.asyncSetUp()
        self.addAsyncCleanup(case.asyncTearDown)
        store = Store(case, "beta10", "policy_drift", "approved")
        await store.begin()
        before = store.files()
        plan = store.service.repository.get(store.record["plan_id"])
        self.assertEqual(store.service.plan_hash(plan), store.record["plan_hash"])
        listed = store.service.list_plans(limit=10)
        self.assertEqual(listed["projection_failure_count"], 1)
        self.assertIn(store.record["plan_id"], json.dumps(listed))
        with self.assertRaises(GovernanceError) as caught:
            store.service.get_plan(store.record["plan_id"])
        self.assertEqual(caught.exception.code, ErrorCode.POLICY_SNAPSHOT_MISMATCH)
        with self.assertRaises(GovernanceError) as caught:
            await store.apply()
        self.assertEqual(caught.exception.code, ErrorCode.POLICY_SNAPSHOT_MISMATCH)
        self.assertEqual(store.files(), before)
        self.assertEqual(store.contacts.calls, [])


if __name__ == "__main__":
    unittest.main()
