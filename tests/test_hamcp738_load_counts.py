"""HAMCP-738 D0: per-call store reads on the house fixture.

Every path the 2.17 stall reports named runs against ``tests.load_fixture``,
and each call's change in the raw store counters is pinned exactly. CI pins
``CI_HOUSE`` (90 plans and 70 tasks of every kind the house has, written by the
current code): the full ``HOUSE`` (about 450 plans) takes about ten minutes to
build, too long for a 30-minute CI shard. Every list is several pages long, so
a whole-store read and a paged read still differ. The Evidence probe
(``tests.test_hamcp738_loop_block_probe``) reports the same counts on the full
house beside each path's event-loop block. The counters are what
drives an event-loop block on a large store: records deserialized, terminal
records deserialized, whole-history scans and navigation-index rebuilds, for
the plan store and the execution-task store.

A path is either pinned or bounded. ``PINS`` holds today's baseline counts,
high ones included, for the paths not fixed yet. When a later HAMCP-738 PR
fixes a path, it moves the path from ``PINS`` to ``BOUNDS`` in the same diff:
a bounded path reads at most ``PAGE_LIMIT + k`` records per call (plan and task
records together) and never scans a whole history. That bound does not depend
on the store size, so a whole-store read breaks it here at 90 plans, and the
Evidence probe applies the same bound on the full house. Wall clock is never
asserted here; the loop-block timing is the Evidence-only probe.

The steps of a sequence run in order on one copy, so a step's counts include
whatever the steps before it left cached; the names say which state each step
sees ("cold" is the first call after startup). The wall-clock budgets that
stop a read early are lifted (``lifted_time_budgets``), so a pin is the whole
read the code asks for on any host, which is the slow-host worst case.
"""

from __future__ import annotations

import asyncio
import dataclasses
import importlib.util
import json
import logging
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from typing import Any, AsyncIterator, Awaitable, Callable
from unittest import mock


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))
sys.path.insert(0, str(ROOT / "hass_mcp_engineering_beta"))

from approval_identity_support import admin_verifier  # noqa: E402
from ha_mcp_engineering import paging  # noqa: E402
from ha_mcp_engineering.approval_web import create_approval_application  # noqa: E402
from ha_mcp_engineering.configuration import Settings  # noqa: E402
from ha_mcp_engineering.f3_runtime import runtime as f3_runtime_module  # noqa: E402
from ha_mcp_engineering.governance import storage as storage_module  # noqa: E402
from tests import load_fixture  # noqa: E402
from tests.load_fixture import (  # noqa: E402
    CI_HOUSE,
    Composition,
    House,
    HouseTemplate,
    STARTUP_PASS_LIMIT,
    release_shared_house_template,
    shared_house_template,
    lifted_time_budgets,
)


# What the tools pass: the response limit less the envelope reserve.
PAGE_BUDGET = (
    next(
        item.default
        for item in dataclasses.fields(Settings)
        if item.name == "response_size_limit"
    )
    - paging.ENVELOPE_RESERVE_CHARS
)

# The page size every listing step asks for.
PAGE_LIMIT = 20

Step = Callable[["House", Any], Awaitable[Any]]

# Baseline pins (HAMCP-738 D0). Only nonzero counters are listed; every other
# counter must not move. A later D PR lowers its path's entry.
# HAMCP-738 D2-F1: ``task_name_checks`` is the task store's names-only
# staleness check (one directory listing, no record opened) on each index
# read; pinned here so its cost per path is reported.
# HAMCP-797: the two interrupted applies stay open (``verification_required``)
# until recovery settles them. Before, the start closed their plans as failed.
# So each path reads two more open plans and two fewer terminal ones, and a
# recovery pass reads a fixed number of records more for each open change.
# HAMCP-797: each synchronous health answer of the start asks the index once
# more, for children that hold locks and have no parent task: two checks.
PINS: dict[str, dict[str, int]] = {
    "startup: service constructed": {
        "plan_records_deserialized": 134,
        "plan_terminal_records_deserialized": 68,
        "plan_index_rebuilds": 1,
        "task_records_deserialized": 70,
        "task_terminal_records_deserialized": 68,
        "task_index_rebuilds": 1,
    },
    # HAMCP-738 D2: the F3 runtime sites read the task index, not list();
    # what remains is each F3 parent's own read (ruling D2-3).
    # HAMCP-883: once per start the recovery looks for a verified task whose
    # plan was not saved: one read more of each F3 task, and of the plan of each
    # verified one.
    # HAMCP-388: the first look at the task index now falls in this step and no
    # longer in the constructor: one check more.
    "startup: runtime recovery and first pass": {
        "plan_records_deserialized": 72,
        "plan_terminal_records_deserialized": 64,
        "task_records_deserialized": 386,
        "task_terminal_records_deserialized": 356,
        "task_name_checks": 266,
    },
    # HAMCP-388: the full read that the constructor did until 2.21.x. It runs
    # after the listeners open.
    "startup: background check of the stored records": {
        "plan_records_deserialized": 90,
        "plan_terminal_records_deserialized": 74,
        "plan_full_history_scans": 1,
        "plan_index_rebuilds": 1,
        "task_records_deserialized": 288,
        "task_terminal_records_deserialized": 280,
        "task_full_history_scans": 1,
        "task_name_checks": 191,
    },
    "list_change_plans cold": {
        "plan_records_deserialized": 20,
        "plan_terminal_records_deserialized": 4,
        "task_records_deserialized": 78,
        "task_terminal_records_deserialized": 52,
        "task_name_checks": 300,
    },
    "list_change_plans warm": {
        "plan_records_deserialized": 20,
        "plan_terminal_records_deserialized": 4,
        "task_records_deserialized": 78,
        "task_terminal_records_deserialized": 52,
        "task_name_checks": 300,
    },
    "list_change_plans awaiting_approval": {
        "plan_records_deserialized": 16,
        "task_name_checks": 176,
        "task_records_deserialized": 2,
    },
    "list_change_plans applied": {
        "plan_records_deserialized": 36,
        "plan_terminal_records_deserialized": 20,
        "task_records_deserialized": 262,
        "task_terminal_records_deserialized": 260,
        "task_name_checks": 276,
    },
    "navigation rebuild": {
        "plan_records_deserialized": 90,
        "plan_terminal_records_deserialized": 74,
        "plan_full_history_scans": 1,
        "plan_index_rebuilds": 1,
    },
    # HAMCP-738 D1a: the stale-index rebuild moved out of the call above
    # into this background job (a whole-store read, measured on its own; the
    # Evidence probe reports its event-loop block).
    "projection rebuild job": {
        "plan_records_deserialized": 90,
        "plan_terminal_records_deserialized": 74,
        "plan_full_history_scans": 1,
    },
    "GET /records cold": {"task_name_checks": 1},
    "GET /records warm": {"task_name_checks": 1},
    "navigation rebuild again": {
        "plan_records_deserialized": 90,
        "plan_terminal_records_deserialized": 74,
        "plan_full_history_scans": 1,
        "plan_index_rebuilds": 1,
    },
    # J-D1a (D56): on the loop a stale index is reported, never scanned.
    "GET /records after rebuild": {"task_name_checks": 1},
    # HAMCP-738 D1a: the projection rebuild job above already checked every
    # plan record through the same health collector, so the plan side reads
    # only the records its memo does not cover.
    "get_server_health cold": {
        "plan_records_deserialized": 16,
        "plan_full_history_scans": 1,
        "task_records_deserialized": 140,
        "task_terminal_records_deserialized": 136,
        "task_full_history_scans": 1,
        "task_name_checks": 101,
    },
    "get_server_health warm": {
        "plan_records_deserialized": 16,
        "plan_full_history_scans": 1,
        "task_records_deserialized": 2,
        "task_full_history_scans": 1,
        "task_name_checks": 1,
    },
    # HAMCP-777: the older open plans are looked through before the new one is
    # stored, so the new one is not read again: one read less.
    "create plan": {
        "plan_records_deserialized": 16,
        "task_name_checks": 9,
    },
    # HAMCP-738 D2: ownership uniqueness answers from a current task index
    # (ruling D2-1) and the legacy conflict check reads only nonterminal
    # tasks. Not a page, so it stays pinned (reported, not gated, by the
    # Evidence probe).
    # HAMCP-881, HAMCP-886: the stored plan is read once more just before each
    # send, so an apply reads one plan record more for each step it sends.
    "apply (new task save)": {
        "plan_records_deserialized": 7,
        "plan_terminal_records_deserialized": 1,
        "task_records_deserialized": 27,
        "task_terminal_records_deserialized": 8,
        "task_name_checks": 31,
    },
    "30 s pass 1": {
        "plan_records_deserialized": 8,
        "task_records_deserialized": 18,
        "task_name_checks": 26,
    },
    "30 s pass 2": {
        "plan_records_deserialized": 6,
        "task_records_deserialized": 12,
        "task_name_checks": 20,
    },
}

# Pinned paths whose full-house count the Evidence probe compares with the
# CI_HOUSE pin. Reported only: a difference means the path scales with the
# house and goes back to the architect (D2 condition for keeping apply
# pinned rather than bounded).
WATCHED_PINS = ("apply (new task save)",)

# HAMCP-805 (E3): paths measured on the dependency model, after the store
# paths, in this order. HAMCP-818 adds the incident and handoff inventory
# reads on the same model.
DEPENDENCY_PATHS = (
    "index_build",
    "configuration_integrity_analysis",
    "incident_inventories",
    "handoff_state_inventory",
    # HAMCP-785: the dependency YAML collection at the HAMCP-749 package volumes.
    "yaml_collection",
    "yaml_collection_file_bound",
)

# Bounded paths: name -> k, the records a call may read beyond PAGE_LIMIT.
# Empty at D0; each D PR moves its own path here from PINS.
BOUNDS: dict[str, int] = {
    # HAMCP-738 D1a (G1): a list call on a stale index serves the page from
    # the last published index and never rebuilds in-call. k covers each
    # row's own execution tasks (78 for the first CI_HOUSE page, about 4 per
    # row; that per-row read is unchanged by D1a).
    "list_change_plans after rebuild": 4 * PAGE_LIMIT,
    # HAMCP-738 D2: the task list pages from the task navigation index and
    # reads only the page's records (20, 4, 20 and 1 on CI_HOUSE).
    "list_execution_tasks": 0,
    "list_execution_tasks state": 0,
    "list_execution_tasks terminal_outcome": 0,
    "list_execution_tasks plan_id": 0,
    # HAMCP-959: the apply of a restart, with the product's own runtime
    # values (29 and 28 on CI_HOUSE). It took them from a read of every plan.
    "own restart apply": PAGE_LIMIT,
    "Home Assistant restart apply": PAGE_LIMIT,
    # HAMCP-805 (E3): the dependency index build and the integrity read on
    # the house-scale dependency model (tests.hamcp805_dependency_house).
    # Neither reads the plan or task store, so k is 0 and the count bound
    # holds at any size; the probe's hard bound is the loop block.
    **{name: 0 for name in DEPENDENCY_PATHS},
}


def bound_violations(name: str, delta: dict[str, int]) -> list[str]:
    """Why ``delta`` breaks the bound for ``name``; empty when within it."""

    allowed = PAGE_LIMIT + BOUNDS[name]
    read = delta.get("plan_records_deserialized", 0) + delta.get(
        "task_records_deserialized", 0
    )
    problems = []
    if read > allowed:
        problems.append(f"{name}: read {read} records, bound {allowed}")
    for key in ("plan_full_history_scans", "task_full_history_scans"):
        if delta.get(key, 0):
            problems.append(f"{name}: {key} {delta[key]}")
    return problems

_TEMPLATE: HouseTemplate | None = None


def setUpModule() -> None:
    global _TEMPLATE
    logging.disable(logging.CRITICAL)
    _TEMPLATE = shared_house_template(CI_HOUSE)


def tearDownModule() -> None:
    # Before the CI shard runner checks for leftover scratch.
    release_shared_house_template(CI_HOUSE)
    logging.disable(logging.NOTSET)


class _RuntimeShim:
    def __init__(self, service):
        self.service = service

    def require(self):
        return self.service


def _client(service):
    import httpx

    app = create_approval_application(
        _RuntimeShim(service), administrator_verifier=admin_verifier()
    )
    return httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app, client=("172.30.32.2", 12345)),
        base_url="http://approval.local",
        headers={
            "X-Ingress-Path": "/api/hassio_ingress/testtoken123",
            "X-Remote-User-Id": "ha-user-1",
        },
    )


async def _with_the_job_held(house: House, call) -> Any:
    """HAMCP-738 D1a: the async page yields inside and between rows, so a
    projection rebuild job it starts would otherwise run inside the call. The
    job is held until the call returns: the call's block and counts are its
    own, and the job is measured as its own step."""

    service = house.service
    release = asyncio.Event()
    run = service._run_projection_rebuild

    async def held() -> None:
        await release.wait()
        await run()

    service._run_projection_rebuild = held
    try:
        return await call()
    finally:
        del service._run_projection_rebuild
        release.set()


def _list_plans(status: str = "", cursor: str = ""):
    # HAMCP-738 D1a (option C): the page built in slices, which the
    # list_change_plans tool awaits (J-D1a).
    async def step(house: House, _client) -> Any:
        return await _with_the_job_held(
            house,
            lambda: house.service.async_list_plans(
                status, PAGE_LIMIT, cursor=cursor, page_budget_chars=PAGE_BUDGET
            ),
        )

    return step


def _list_tasks(**filters: str):
    async def step(house: House, _client) -> Any:
        return house.service.list_execution_tasks(
            limit=PAGE_LIMIT, page_budget_chars=PAGE_BUDGET, **filters
        )

    return step


async def _navigation_rebuild(house: House, _client) -> Any:
    # Any whole-store listing rebuilds the navigation index and leaves the
    # projection index stale (the HAMCP-739 trigger map).
    return house.service.repository.list()


async def _records(house: House, client) -> Any:
    response = await client.get("/records")
    if response.status_code != 200:
        raise AssertionError(f"GET /records returned {response.status_code}")
    return response


async def _health(house: House, _client) -> Any:
    return await house.service.async_health_summary(
        home_assistant_status="ok", home_assistant_websocket_status="ok"
    )


async def _projection_rebuild_job(house: House, _client) -> Any:
    # HAMCP-738 D1a: a stale list call on the event loop starts one background
    # job and returns. The job is measured as its own step, so its reads are
    # not counted in whichever later step it would otherwise run beside.
    job = house.service.projection_rebuild_job()
    if job is not None:
        await job
    return job


async def _first_task_plan(house: House) -> str:
    for task in house.service.task_repository.list():
        if task.state.value == "failed_post_dispatch":
            return task.plan_id
    raise AssertionError("the fixture has no failed_post_dispatch task")


# The read paths, in order, on one copy.
READ_SEQUENCE: tuple[tuple[str, Step], ...] = (
    ("list_change_plans cold", _list_plans()),
    ("list_change_plans warm", _list_plans()),
    ("list_change_plans awaiting_approval", _list_plans("awaiting_approval")),
    ("list_change_plans applied", _list_plans("applied")),
    ("navigation rebuild", _navigation_rebuild),
    ("list_change_plans after rebuild", _list_plans()),
    ("projection rebuild job", _projection_rebuild_job),
    ("GET /records cold", _records),
    ("GET /records warm", _records),
    ("navigation rebuild again", _navigation_rebuild),
    ("GET /records after rebuild", _records),
    ("list_execution_tasks", _list_tasks()),
    ("list_execution_tasks state", _list_tasks(state="failed_post_dispatch")),
    (
        "list_execution_tasks terminal_outcome",
        _list_tasks(terminal_outcome="succeeded_verified"),
    ),
    ("get_server_health cold", _health),
    ("get_server_health warm", _health),
)


class _HouseCase(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        if _TEMPLATE is None:
            self.skipTest("the house template was not built")
        self.scratch = tempfile.TemporaryDirectory(prefix="hamcp738-copy-")
        self.budgets = lifted_time_budgets()
        self.budgets.__enter__()
        self.house = await _TEMPLATE.open_copy(
            Path(self.scratch.name) / "house", **self.open_options()
        )
        self.client = _client(self.house.service)

    async def asyncTearDown(self) -> None:
        await self.house.service.aclose_projection_rebuild()
        await self.client.aclose()
        self.house.close()
        self.budgets.__exit__(None, None, None)
        self.scratch.cleanup()

    def open_options(self) -> dict[str, Any]:
        return {}

    async def measure(self, step: Step) -> dict[str, int]:
        before = self.house.counters()
        await step(self.house, self.client)
        after = self.house.counters()
        return {key: after[key] - before[key] for key in before if after[key] != before[key]}

    def assertPinned(self, name: str, delta: dict[str, int]) -> None:
        if name in BOUNDS:
            self.assertEqual(bound_violations(name, delta), [], name)
        else:
            self.assertEqual(delta, PINS[name], name)


class SharedTemplateReleaseTests(unittest.TestCase):
    """A shared template is removed at module teardown, not only at exit.

    The CI shard runner fails a shard on scratch left when its tests finish,
    and ``atexit`` runs after that check.
    """

    def test_release_removes_the_template_now(self) -> None:
        composition = Composition(pending=1)  # no module builds this one
        directory = tempfile.TemporaryDirectory(prefix="hamcp738-house-")
        load_fixture._SHARED[composition] = HouseTemplate(directory, state=None)
        release_shared_house_template(composition)
        self.assertFalse(Path(directory.name).exists())
        self.assertNotIn(composition, load_fixture._SHARED)
        release_shared_house_template(composition)  # nothing left to remove

    def test_module_teardown_releases_the_ci_template(self) -> None:
        with mock.patch(
            f"{__name__}.release_shared_house_template"
        ) as release:
            tearDownModule()
        logging.disable(logging.CRITICAL)
        release.assert_called_once_with(CI_HOUSE)


class HouseCompositionTests(_HouseCase):
    """The fixture has every kind of plan and task, built by the writers."""

    async def test_composition(self) -> None:
        plans = self.house.service.repository
        tasks = self.house.service.task_repository.list()
        self.assertEqual(len(plans.list()), CI_HOUSE.plans)
        self.assertEqual(len(tasks), CI_HOUSE.applies)
        # As written: a cut-off apply already says that it needs verification
        # (HAMCP-797), because its write may have been sent.
        written = {
            json.loads(path.read_text(encoding="utf-8"))["status"]
            for path in (_TEMPLATE.root / "plans").glob("*.json")
        }
        self.assertLessEqual(
            {
                "applied",
                "failed",
                "awaiting_approval",
                "approved",
                "verification_required",
            },
            written,
        )
        # As served after the restart: the expired plans read as expired.
        served = {plan.status.value for plan in plans.list()}
        self.assertLessEqual(
            {"applied", "failed", "awaiting_approval", "approved", "expired"}, served
        )


def startup_deltas(house: House) -> dict[str, dict[str, int]]:
    """The startup steps' counter deltas, from a freshly opened house."""

    constructed = house.startup_metrics["service_constructed"]
    recovered = house.startup_metrics["runtime_recovered"]
    checked = house.startup_metrics["store_checked"]
    return {
        "startup: service constructed": {
            key: value for key, value in constructed.items() if value
        },
        "startup: runtime recovery and first pass": {
            key: recovered[key] - constructed[key]
            for key in recovered
            if recovered[key] != constructed[key]
        },
        "startup: background check of the stored records": {
            key: checked[key] - recovered[key]
            for key in checked
            if checked[key] != recovered[key]
        },
    }


class StartupCountTests(_HouseCase):
    def test_startup(self) -> None:
        for name, delta in startup_deltas(self.house).items():
            with self.subTest(name):
                self.assertPinned(name, delta)


class ReadPathCountTests(_HouseCase):
    async def test_read_paths(self) -> None:
        for name, step in READ_SEQUENCE:
            with self.subTest(name):
                self.assertPinned(name, await self.measure(step))
        plan_id = await _first_task_plan(self.house)
        with self.subTest("list_execution_tasks plan_id"):
            self.assertPinned(
                "list_execution_tasks plan_id",
                await self.measure(_list_tasks(plan_id=plan_id)),
            )


class WritePathCountTests(_HouseCase):
    async def test_write_paths(self) -> None:
        house = self.house
        house.add("synthetic_auto_new")

        async def create(house: House, _client) -> Any:
            return await house.update_plan("synthetic_auto_new")

        with self.subTest("create plan"):
            self.assertPinned("create plan", await self.measure(create))

        page = house.service.list_plans("approved", 1, page_budget_chars=PAGE_BUDGET)
        approved = page["plans"][0]
        created = {"plan_id": approved["plan_id"], "plan_hash": approved["plan_hash"]}

        async def apply(house: House, _client) -> Any:
            return await house.apply(created)

        house.tick()
        with self.subTest("apply (new task save)"):
            delta = await self.measure(apply)
            self.assertPinned("apply (new task save)", delta)
            # Architect condition on keeping apply pinned (D2): no
            # whole-history scan, stated apart from the exact pin.
            for key in ("plan_full_history_scans", "task_full_history_scans"):
                self.assertEqual(delta.get(key, 0), 0, key)

        for index in range(2):
            house.tick(30)

            async def recovery(house: House, _client) -> Any:
                return await house.recovery_pass("periodic")

            name = f"30 s pass {index + 1}"
            with self.subTest(name):
                self.assertPinned(name, await self.measure(recovery))


async def restart_applies(house: House) -> AsyncIterator[tuple[str, Any]]:
    """HAMCP-959: each restart's apply, to be run before the next is asked for.

    Making the plan reads every open plan (HAMCP-887) and is not in the step.
    """

    async def applied(plan: dict[str, Any]) -> None:
        result = await house.apply(plan)
        if result["task_state"] != "observing":
            raise AssertionError(f"the restart was not sent: {result['task_state']}")

    await house.admit_restarts()
    own = await house.approved_restart("self")
    yield "own restart apply", lambda: applied(own)
    # Its new process ends it, which frees the locks the next one needs.
    house.lifecycle.process_instance_id = "synthetic-process-after-the-restart"
    for _ in range(4):
        house.tick(60)
        await house.recovery_pass("periodic")
        plan = house.service.repository.get(own["plan_id"])
        if plan.status.value == "applied":
            break
    else:
        raise AssertionError(f"the own restart did not verify: {plan.status.value}")
    core = await house.approved_restart()
    yield "Home Assistant restart apply", lambda: applied(core)


class RestartApplyCountTests(_HouseCase):
    async def test_restart_applies(self) -> None:
        async for name, apply in restart_applies(self.house):
            with self.subTest(name):
                self.assertPinned(
                    name, await self.measure(lambda _house, _client: apply())
                )


# Every measured path, in the order the tests measure it.
MEASURED = (
    "startup: service constructed",
    "startup: runtime recovery and first pass",
    "startup: background check of the stored records",
    *(name for name, _step in READ_SEQUENCE),
    "list_execution_tasks plan_id",
    "create plan",
    "apply (new task save)",
    "30 s pass 1",
    "30 s pass 2",
    "own restart apply",
    "Home Assistant restart apply",
    *DEPENDENCY_PATHS,
)


class PinTableTests(unittest.TestCase):
    """Each measured path is pinned or bounded, never both, never neither."""

    def test_every_path_is_pinned_or_bounded(self) -> None:
        self.assertEqual(set(PINS) | set(BOUNDS), set(MEASURED))
        self.assertEqual(set(PINS) & set(BOUNDS), set())
        self.assertTrue(all(k >= 0 for k in BOUNDS.values()))
        # A watched path is compared with its pin, so it must have one.
        self.assertLessEqual(set(WATCHED_PINS), set(PINS))


class BoundCatchesWholeStoreReadTests(_HouseCase):
    """The bound fails a whole-store read on the 90-plan house.

    A navigation rebuild lists every plan, which is what a regressed
    bounded path would do; checked against a bound with k = 0, it must fail.
    """

    async def test_whole_store_read_breaks_the_bound(self) -> None:
        delta = await self.measure(_navigation_rebuild)
        with mock.patch.dict(BOUNDS, {"navigation rebuild": 0}):
            problems = bound_violations("navigation rebuild", delta)
            self.assertTrue(problems, delta)
            with self.assertRaises(AssertionError):
                self.assertPinned("navigation rebuild", delta)


_UNCOUNTED_LOAD = (
    "            self.records_deserialized += 1\n",
    "            pass  # HAMCP-738 mutant: the plan-load counter is gone\n",
)


def _uncounted_repository():
    path = Path(storage_module.__file__)
    source = path.read_text(encoding="utf-8")
    old, new = _UNCOUNTED_LOAD
    if source.count(old) != 1:
        raise AssertionError(f"mutant anchor found {source.count(old)} times")
    package = storage_module.__name__.rsplit(".", 1)[0]
    name = f"{package}._hamcp738_mutant"
    spec = importlib.util.spec_from_loader(name, loader=None)
    mutant = importlib.util.module_from_spec(spec)
    mutant.__package__ = package
    mutant.__file__ = str(path)
    sys.modules[name] = mutant
    try:
        exec(compile(source.replace(old, new), f"{path}<mutant>", "exec"), mutant.__dict__)
    finally:
        del sys.modules[name]
    return mutant.ChangePlanRepository


class UncountedLoadMutantTests(_HouseCase):
    """The harness fails if the store stops counting its plan loads."""

    def open_options(self) -> dict[str, Any]:
        return {"repository_class": _uncounted_repository()}

    async def test_mutant_fails_the_pins(self) -> None:
        with self.assertRaises(AssertionError):
            self.assertPinned("list_change_plans cold", await self.measure(_list_plans()))


class StartupRetryTests(unittest.IsolatedAsyncioTestCase):
    """HAMCP-835: the fixture takes a bounded number of readiness passes."""

    async def restart(self, truncated: int) -> tuple[Any, list[str]]:
        """Restart a copied house whose first ``truncated`` passes have no time."""

        if _TEMPLATE is None:
            self.skipTest("the house template was not built")
        scratch = tempfile.TemporaryDirectory(prefix="hamcp835-")
        self.addCleanup(scratch.cleanup)
        with lifted_time_budgets():
            house = await _TEMPLATE.open_copy(Path(scratch.name) / "house")
            self.addCleanup(house.close)
            real = house.recovery_pass
            passes: list[str] = []

            # A clock only a pass advances: the first takes 2 s, a later one 5 s.
            clock = [10.0]

            async def recovery_pass(trigger: str) -> None:
                passes.append(trigger)
                clock[0] += 2.0 if len(passes) == 1 else 5.0
                if len(passes) > truncated:
                    return await real(trigger)
                with mock.patch.object(
                    f3_runtime_module, "RECOVERY_SWEEP_TIME_BUDGET_SECONDS", 0.0
                ):
                    await real(trigger)

            house.recovery_pass = recovery_pass
            with mock.patch.object(load_fixture, "time", SimpleNamespace(
                perf_counter=lambda: clock[0]
            )):
                await house.start_runtime()
        return house, passes

    async def test_one_pass_is_enough_when_the_first_completes(self) -> None:
        house, passes = await self.restart(truncated=0)
        self.assertEqual((passes, house.startup_passes), (["startup"], 1))

    async def test_a_truncated_first_pass_is_retried(self) -> None:
        house, passes = await self.restart(truncated=1)
        self.assertEqual((passes, house.startup_passes), (["startup"] * 2, 2))
        self.assertEqual(house.startup_first_pass_ms, 2000.0)
        self.assertTrue(house.runtime.readiness_state()["execution_ready"])

    async def test_the_retry_stops_at_the_limit(self) -> None:
        self.assertEqual(STARTUP_PASS_LIMIT, 3)
        with self.assertRaisesRegex(AssertionError, "not ready"):
            await self.restart(truncated=STARTUP_PASS_LIMIT)

    async def test_the_last_allowed_pass_can_complete(self) -> None:
        house, passes = await self.restart(truncated=STARTUP_PASS_LIMIT - 1)
        self.assertEqual((passes, house.startup_passes), (["startup"] * 3, 3))
        self.assertTrue(house.runtime.readiness_state()["execution_ready"])


class ProbeMeasuresThePinsTests(unittest.IsolatedAsyncioTestCase):
    """The Evidence probe's measurement, run here on ``CI_HOUSE``.

    ``measure_paths`` is the function the probe runs on the full house. With
    the budgets lifted, its counts on this house must be the pins, so the
    probe's "cold" is the first ``list_plans`` after startup, not a rebuild
    left by a size check on the measured copy.
    """

    async def test_probe_counts_are_the_pins(self) -> None:
        if _TEMPLATE is None:
            self.skipTest("the house template was not built")
        # Imported here: the probe module imports this one.
        from tests import test_hamcp738_loop_block_probe as probe
        from tests.test_hamcp738_loop_block_probe import (
            measure_paths,
            template_composition,
        )

        self.assertEqual(
            template_composition(_TEMPLATE), (CI_HOUSE.plans, CI_HOUSE.applies)
        )
        with lifted_time_budgets(), tempfile.TemporaryDirectory(
            prefix="hamcp738-probe-ci-"
        ) as scratch, mock.patch.dict(probe.YAML_PACKAGES, {
            # The counts here do not depend on the volume; the paths still run.
            "yaml_collection": 2, "yaml_collection_file_bound": 3,
        }):
            startup_passes: dict[str, float] = {}
            _blocks, counts = await measure_paths(
                _TEMPLATE, Path(scratch) / "house", startup_passes=startup_passes
            )
        self.assertEqual(startup_passes["passes"], 1)
        self.assertGreater(startup_passes["first_pass_ms"], 0.0)
        self.assertEqual(set(counts), set(MEASURED))
        # The R734-01 property, stated alone: no full-history scan on cold.
        self.assertEqual(counts["list_change_plans cold"], PINS["list_change_plans cold"])
        for name in MEASURED:
            with self.subTest(name):
                if name in BOUNDS:
                    self.assertEqual(bound_violations(name, counts[name]), [], name)
                else:
                    self.assertEqual(counts[name], PINS[name], name)


if __name__ == "__main__":
    unittest.main()
