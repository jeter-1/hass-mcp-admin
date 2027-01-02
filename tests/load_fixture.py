"""HAMCP-738 D0: a house-scale governance store, built by the current writers.

``build_house`` seeds an empty governance root through the real
``ChangeGovernanceService`` and the real F3 runtime, over the HAMCP-155
synthetic Core (automation configuration store, entity registry and state
machine). It never writes a JSON record itself: every plan, task and F3 child
on disk is what the current code writes, so no persisted historical fixture is
committed and the fixture-provenance rule does not arise. Every identifier is
synthetic (``synthetic_auto_<n>``, ``light.synthetic_...``).

The composition (``HOUSE``) is about the size of the house store in the 2.17
stall reports: about 450 plans, among them about 30 large delete plans whose
stored pre-images sit near the approval-review bound, a mix of terminal and
nonterminal plans, and about 350 execution tasks with F3 children.

Building it takes minutes, so it is built once per process
(``shared_house_template``) and copied per test (``HouseTemplate.open_copy``). Only the build stubs ``os.fsync``
and silences logging; neither changes the bytes written. ``House.open``
constructs the service and F3 runtime over a copy, with the synthetic Core
restored to the state the build left, which is the shape of a restart.
"""

from __future__ import annotations

import asyncio
import atexit
from contextlib import contextmanager
from copy import deepcopy
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
import logging
import os
from pathlib import Path
import shutil
import sys
import tempfile
import time
from typing import Any, Iterator
from unittest import mock


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "hass_mcp_engineering_beta"))

from ha_mcp_engineering.audit import AuditLogger  # noqa: E402
from ha_mcp_engineering.errors import HomeAssistantApiError  # noqa: E402
from ha_mcp_engineering.f3_runtime import runtime as f3_runtime_module  # noqa: E402
from ha_mcp_engineering.f3_runtime.runtime import F3RuntimeIntegration  # noqa: E402
from ha_mcp_engineering.governance.configuration_delete import (  # noqa: E402
    CAPABILITY_IDENTITIES,
)
from ha_mcp_engineering.governance.entity_metadata_disclosure import (  # noqa: E402
    runtime_consumer_evidence,
)
from ha_mcp_engineering.governance.resources import (  # noqa: E402
    ConfigurationResourceGateway,
)
from ha_mcp_engineering.governance import service as service_module  # noqa: E402
from ha_mcp_engineering.governance.service import (  # noqa: E402
    ChangeGovernanceService,
)
from ha_mcp_engineering.governance.storage import ChangePlanRepository  # noqa: E402
from ha_mcp_engineering.providers.native_operational import (  # noqa: E402
    NativeDispatchResult,
    NativeProviderEvidence,
)
from ha_mcp_engineering.request_context import begin_request, end_request  # noqa: E402

from tests.hamcp069a_entity_fixtures import (  # noqa: E402
    SyntheticRegistryRest,
)
from tests.hamcp069b_fixtures import (  # noqa: E402
    PROFILES_069B,
    SyntheticExposureWebSocket,
    exposure_snapshot,
)
from tests.hamcp155_fixtures import (  # noqa: E402
    PROFILES_155,
    REVIEWER,
    AdmittingDeleteCore,
    SyntheticConfigurationRest,
    automation_config,
)


START = datetime(2026, 10, 22, 12, 0, tzinfo=timezone.utc)
CALLER = "hamcp738-mcp-caller"
STARTUP_PASS_LIMIT = 3
AUDIT_SECRET = "hamcp738-synthetic-audit"
# A delete plan's stored pre-image: 200 actions is about 177 KB on disk. The
# approval-review bound refuses a plan near 222 actions (about 196 KB).
LARGE_DELETE_ACTIONS = 200


@dataclass(frozen=True)
class Composition:
    """How many plans of each kind ``build_house`` writes, in build order."""

    expired: int = 30
    applied_updates: int = 280
    applied_multi_updates: int = 20
    applied_large_deletes: int = 20
    failed_applies: int = 20
    interrupted_applies: int = 10
    pending_large_deletes: int = 10
    approved_unapplied: int = 20
    pending: int = 40
    # HAMCP-809 (A2 LOAD RULE): the house's installed add-ons and how many are
    # started. They are Supervisor inventory only and write no plan or task.
    addons: int = 40
    started_addons: int = 25

    @property
    def plans(self) -> int:
        return (
            self.expired
            + self.applied_updates
            + self.applied_multi_updates
            + self.applied_large_deletes
            + self.failed_applies
            + self.interrupted_applies
            + self.pending_large_deletes
            + self.approved_unapplied
            + self.pending
        )

    @property
    def applies(self) -> int:
        return (
            self.applied_updates
            + self.applied_multi_updates
            + self.applied_large_deletes
            + self.failed_applies
            + self.interrupted_applies
        )


HOUSE = Composition()

# The same kinds at a fifth of the size, for the CI count pins: the house build
# takes about ten minutes on a fast host, and a CI unit shard has 30. Every
# list is still several pages long, so a whole-store read and a paged read
# give different counts.
CI_HOUSE = Composition(
    expired=6,
    applied_updates=56,
    applied_multi_updates=4,
    applied_large_deletes=4,
    failed_applies=4,
    interrupted_applies=2,
    pending_large_deletes=2,
    approved_unapplied=4,
    pending=8,
)


# HAMCP-809 (A2 LOAD RULE): the large house beside HOUSE's 40 (25 started).
LARGE_HOUSE_ADDONS = Composition(addons=200, started_addons=120)


def house_addons(composition: Composition = HOUSE) -> list[dict[str, Any]]:
    """The composition's synthetic Supervisor ``/addons`` list items."""

    return [
        {
            "slug": f"local_synthetic_{index:03d}",
            "name": f"Synthetic add-on {index:03d}",
            "description": "Synthetic add-on",
            "repository": "local",
            "state": "started" if index < composition.started_addons else "stopped",
            "version": "1.0.0",
            "version_latest": "1.1.0" if index % 5 == 0 else "1.0.0",
            "update_available": index % 5 == 0,
        }
        for index in range(composition.addons)
    ]


def large_automation(target_id: str, actions: int = LARGE_DELETE_ACTIONS) -> dict[str, Any]:
    config = automation_config(target_id)
    config["actions"] = [
        {
            "action": "light.turn_on",
            "target": {"entity_id": f"light.synthetic_{target_id}_{index}"},
            "data": {"brightness": index % 255},
        }
        for index in range(actions)
    ]
    return config


class HouseRest(SyntheticConfigurationRest):
    """The HAMCP-155 synthetic Core plus a configurable POST failure."""

    def __init__(self, websocket: SyntheticExposureWebSocket) -> None:
        super().__init__(websocket)
        # When set, a configuration POST raises this instead of answering.
        self.post_failure: BaseException | None = None

    async def request(self, method: str, path: Any, **kwargs: Any) -> Any:
        if (
            method == "POST"
            and self.post_failure is not None
            and self._split(str(path)) is not None
        ):
            raise self.post_failure
        return await super().request(method, path, **kwargs)


class _RestartingHomeAssistant:
    """Home Assistant as the restart gateway reads it and sends to it."""

    async def request(self, _method: str, _path: Any, **_kwargs: Any) -> Any:
        return {"location_name": "Synthetic Home", "version": "2026.12.0"}

    async def probe(self, operation: str) -> NativeProviderEvidence:
        return NativeProviderEvidence(operation)

    async def restart_home_assistant(self, *, before_dispatch: Any) -> Any:
        intent = before_dispatch()
        if intent is not None:
            await intent
        return NativeDispatchResult(
            provider_evidence=NativeProviderEvidence("restart_home_assistant"),
            provider_response_received=True,
            response={"success": True, "restart_initiated": True},
        )


@dataclass
class CoreState:
    """The synthetic Core state a build leaves, restored on every open."""

    configs: dict[str, dict[str, dict[str, Any]]]
    entries: dict[str, dict[str, Any]]
    states: set[str]
    deleted_entries: dict[tuple[str, str], dict[str, Any]]
    clock: datetime


@dataclass
class House:
    """The real service and F3 runtime over one governance root."""

    root: Path
    clock: list[datetime]
    ws: SyntheticExposureWebSocket
    rest: HouseRest
    gateway: ConfigurationResourceGateway
    service: ChangeGovernanceService
    core: AdmittingDeleteCore
    runtime: F3RuntimeIntegration | None = None
    context: Any = None
    # The gateway of the restarts, once ``admit_restarts`` has added one.
    lifecycle: Any = None
    startup_metrics: dict[str, dict[str, int]] = field(default_factory=dict)
    # HAMCP-835: readiness passes the last start took, and the first one's time
    # (reported by the Evidence probe, never asserted).
    startup_passes: int = 0
    startup_first_pass_ms: float = 0.0

    @classmethod
    async def open(
        cls,
        root: Path,
        state: CoreState | None = None,
        *,
        repository_class: type[ChangePlanRepository] = ChangePlanRepository,
    ) -> "House":
        """Construct the service and runtime and run startup recovery."""

        ws = SyntheticExposureWebSocket()
        gateway = ConfigurationResourceGateway(SyntheticRegistryRest(ws), ws)
        snapshot = exposure_snapshot()

        async def snapshot_reader(*, fenced: bool) -> Any:
            return snapshot

        gateway.entity_metadata_consumer_evidence = runtime_consumer_evidence(
            snapshot_reader
        )
        gateway.availability_exposure_snapshot_reader = snapshot_reader
        rest = HouseRest(ws)
        gateway.rest_client = rest
        gateway.entity_metadata.rest_client = rest
        clock = [START]
        if state is not None:
            rest.configs = deepcopy(state.configs)
            ws.entries.clear()
            ws.entries.update(deepcopy(state.entries))
            rest.states = set(state.states)
            rest.deleted_entries = deepcopy(state.deleted_entries)
            clock[0] = state.clock
        repository = repository_class(root / "plans")
        service = ChangeGovernanceService(
            repository,
            gateway,
            AuditLogger(str(root / "audit.jsonl"), AUDIT_SECRET),
            now=lambda: clock[0],
            entity_metadata_gateway=gateway.entity_metadata,
            entity_metadata_snapshot_reader=snapshot_reader,
            entity_availability_exposure_gateway=gateway.availability_exposure,
            entity_availability_exposure_snapshot_reader=snapshot_reader,
        )
        service.configuration_delete_gateway = gateway.configuration_delete
        house = cls(
            root=root,
            clock=clock,
            ws=ws,
            rest=rest,
            gateway=gateway,
            service=service,
            core=AdmittingDeleteCore(PROFILES_069B | PROFILES_155),
        )
        house.startup_metrics["service_constructed"] = house.counters()
        await house.start_runtime()
        house.startup_metrics["runtime_recovered"] = house.counters()
        # HAMCP-388: the full check of the stored records, which the server
        # runs in the background once its listeners are open.
        service.health_summary()
        house.startup_metrics["store_checked"] = house.counters()
        telemetry, house.context = begin_request("hamcp738-request")
        telemetry.caller_id = CALLER
        return house

    async def start_runtime(self) -> None:
        self.runtime = F3RuntimeIntegration(
            service=self.service,
            storage_root=str(self.root / "plans"),
            configuration_gateway=self.gateway,
            backup_gateway=None,
            lifecycle_gateway=self.lifecycle,
            retention_days=90,
            core_runtime=self.core,
        )
        self.service.f3_runtime = self.runtime
        # HAMCP-835: a first pass cut short by its time budget leaves the
        # runtime not ready; the application would take further passes.
        for attempt in range(1, STARTUP_PASS_LIMIT + 1):
            began = time.perf_counter()
            await self.recovery_pass("startup")
            if attempt == 1:
                self.startup_first_pass_ms = round(
                    (time.perf_counter() - began) * 1000, 1
                )
            self.startup_passes = attempt
            readiness = self.runtime.readiness_state()
            if readiness["execution_ready"] and not readiness["faults"]:
                break
        else:
            raise AssertionError(f"house runtime is not ready: {readiness}")

        async def no_sleep(seconds: float) -> None:
            return None

        for identity in CAPABILITY_IDENTITIES.values():
            self.runtime.registry.adapter(identity)._sleep = no_sleep

    async def admit_restarts(self) -> None:
        """HAMCP-959: start again with the restarts, over the same store.

        The gateway is the product's, with the product's own runtime values
        over this store; the Supervisor and Home Assistant are synthetic. A
        restart is accepted and nothing happens: the own add-on's is proven by
        ``self.lifecycle.process_instance_id`` changing.
        """

        from tests.f3_operational_fixtures import ProductRuntimeSnapshot
        from tests.test_hamcp809_addon_lifecycle import (
            FakeSupervisor,
            gateway,
            self_record,
        )

        supervisor = FakeSupervisor()
        supervisor.self_record = self_record()
        self.lifecycle = gateway(supervisor)
        self.lifecycle.runtime_snapshot = ProductRuntimeSnapshot(
            self.root, service=self.service
        )
        self.lifecycle.rest = _RestartingHomeAssistant()
        self.lifecycle.native = _RestartingHomeAssistant()

        async def valid() -> dict[str, Any]:
            return {"status": "valid"}

        self.lifecycle.configuration_validation = valid
        self.service.lifecycle_gateway = self.lifecycle
        await self.start_runtime()

    async def approved_restart(self, target: str = "") -> dict[str, Any]:
        """A restart plan, ready to apply: an add-on's, or Home Assistant's."""

        created = await (
            self.service.create_addon_restart_plan(addon_slug=target)
            if target
            else self.service.create_home_assistant_restart_plan()
        )
        await self.approve(created["plan"])
        self.tick()
        return created["plan"]

    async def recovery_pass(self, trigger: str) -> None:
        """``application._run_f3_recovery_pass`` without the typed families.

        The fan, power, helper-value and device-configuration services are not
        composed here; their passes read their own stores, not these.
        """

        await self.runtime.recover_once(trigger)
        await self.service.reconcile_execution_tasks(trigger=trigger)
        await self.service.reconcile_operational_plans(trigger=trigger)

    def close(self) -> None:
        if self.context is not None:
            end_request(self.context)
            self.context = None

    def core_state(self) -> CoreState:
        return CoreState(
            configs=deepcopy(self.rest.configs),
            entries=deepcopy(self.ws.entries),
            states=set(self.rest.states),
            deleted_entries=deepcopy(self.rest.deleted_entries),
            clock=self.clock[0],
        )

    def counters(self) -> dict[str, int]:
        """Raw store counters; reading them never rebuilds an index."""

        plans = self.service.repository
        tasks = self.service.task_repository
        return {
            "plan_records_deserialized": plans.records_deserialized,
            "plan_terminal_records_deserialized": plans.terminal_records_deserialized,
            "plan_full_history_scans": plans.full_history_scan_count,
            "plan_index_rebuilds": plans.index_rebuild_count,
            "task_records_deserialized": tasks.records_deserialized,
            "task_terminal_records_deserialized": tasks.terminal_records_deserialized,
            "task_full_history_scans": tasks.full_history_scan_count,
            "task_index_rebuilds": tasks.index_rebuild_count,
            # HAMCP-738 D2-F1: listings of the task store root's names, one
            # per task-index staleness check (no record read).
            "task_name_checks": tasks.name_check_count,
        }

    def tick(self, seconds: float = 2) -> None:
        self.clock[0] += timedelta(seconds=seconds)

    # -- writers ---------------------------------------------------------------

    def add(self, target_id: str, config: dict[str, Any] | None = None) -> None:
        self.rest.add(
            "automation",
            target_id,
            automation_config(target_id) if config is None else config,
        )

    async def update_plan(self, *target_ids: str) -> dict[str, Any]:
        operations = []
        for index, target_id in enumerate(target_ids):
            proposed = deepcopy(self.rest.configs["automation"][target_id])
            proposed.pop("id", None)
            proposed["description"] = f"Synthetic revision {self.clock[0].isoformat()}"
            operations.append(
                {
                    "operation_id": f"op_{index}",
                    "resource_type": "automation",
                    "action": "update",
                    "target_id": target_id,
                    "depends_on": [],
                    "proposed_config": proposed,
                }
            )
        return await self.service.create_configuration_plan(
            title=f"Synthetic update {target_ids[0]}",
            description="Synthetic house-scale fixture",
            operations=operations,
        )

    async def delete_plan(self, target_id: str) -> dict[str, Any]:
        return await self.service.create_configuration_delete_plan(
            {
                "reason": "Synthetic cleanup",
                "deletions": [
                    {"resource_type": "automation", "target_id": target_id}
                ],
            }
        )

    async def approve(self, created: dict[str, Any]) -> dict[str, Any]:
        """Exact-hash external approval, as ``hamcp155_fixtures`` does it."""

        service = self.service
        pending = service.approve(created["plan_id"], created["plan_hash"])
        if "challenge_id" not in pending:
            raise AssertionError(f"approval did not issue a challenge: {pending}")
        _review, csrf = await service.issue_external_csrf(
            created["plan_id"], pending["challenge_id"]
        )
        granted = await service.decide_external_approval(
            plan_id=created["plan_id"],
            challenge_id=pending["challenge_id"],
            expected_plan_hash=created["plan_hash"],
            approval_kind=pending["approval_kind"],
            approval_action=pending["approval_action"],
            csrf_nonce=csrf,
            decision="approve",
            approver_principal=REVIEWER,
        )
        for _ in range(2):
            if granted.get("status") != "approval_pending":
                return granted
            # Elevated plans: the second step, with the HAMCP-213
            # safety-critical acknowledgement when the review asks for it.
            review, csrf = await service.issue_external_csrf(
                created["plan_id"], granted["challenge_id"]
            )
            safety = review.get("safety_critical_acknowledgement")
            acknowledgement = (
                {
                    "acknowledged_objects": tuple(
                        row["object_ref"] for row in safety["objects"]
                    ),
                    "acknowledged_projection_hash": safety["projection_hash"],
                }
                if safety
                else {}
            )
            granted = await service.decide_external_approval(
                plan_id=created["plan_id"],
                challenge_id=granted["challenge_id"],
                expected_plan_hash=created["plan_hash"],
                approval_kind=granted["approval_kind"],
                approval_action=granted["approval_action"],
                csrf_nonce=csrf,
                decision="approve",
                approver_principal=REVIEWER,
                **acknowledgement,
            )
        if granted.get("status") != "approval_pending":
            return granted
        raise AssertionError("approval did not settle")

    async def apply(self, created: dict[str, Any]) -> dict[str, Any]:
        return await self.service.apply(created["plan_id"], created["plan_hash"])


@contextmanager
def lifted_time_budgets() -> Iterator[None]:
    """Lift the wall-clock budgets that stop a read early.

    ``list_plans`` (2 s), the F3 recovery sweep (5 s) and operational
    reconciliation (10 s) stop when the host is slow, so the records they read
    depend on the machine. With the budgets lifted, the build leaves the same
    store everywhere and a count is the whole read the code asks for: the
    slow-host worst case. The budgets themselves have their own tests
    (HAMCP-626 and the recovery-sweep tests).
    """

    unbounded = float("inf")
    with mock.patch.object(
        ChangeGovernanceService, "_plan_list_time_budget", unbounded
    ), mock.patch.object(
        f3_runtime_module, "RECOVERY_SWEEP_TIME_BUDGET_SECONDS", unbounded
    ), mock.patch.object(
        service_module, "OPERATIONAL_RECONCILIATION_TIME_BUDGET_SECONDS", unbounded
    ):
        yield


@contextmanager
def _fast_build() -> Iterator[None]:
    """Only while building: no fsync, no logging, no wall-clock budgets.

    The bytes each writer produces are unchanged.
    """

    previous = logging.root.manager.disable
    logging.disable(logging.CRITICAL)
    try:
        with mock.patch.object(os, "fsync", lambda _fd: None), lifted_time_budgets():
            yield
    finally:
        logging.disable(previous)


async def build_house(root: Path, composition: Composition = HOUSE) -> CoreState:
    """Seed ``root`` through the real writers; return the Core state left."""

    with _fast_build():
        house = await House.open(root)
        try:
            await _seed(house, composition)
            return house.core_state()
        finally:
            house.close()


async def _seed(house: House, composition: Composition) -> None:
    counter = iter(range(1_000_000))

    def target(prefix: str = "synthetic_auto", config=None) -> str:
        target_id = f"{prefix}_{next(counter)}"
        house.add(target_id, config)
        return target_id

    async def applied(created: dict[str, Any]) -> dict[str, Any]:
        await house.approve(created)
        house.tick()
        result = await house.apply(created)
        house.tick()
        return result

    # Plans that expire unapproved: created first, then the clock passes their
    # default 120-minute lifetime before anything else is written.
    for _ in range(composition.expired):
        await house.update_plan(target())
        house.tick()
    house.tick(3 * 60 * 60)

    for _ in range(composition.applied_updates):
        await applied(await house.update_plan(target()))
    for _ in range(composition.applied_multi_updates):
        await applied(await house.update_plan(target(), target(), target()))
    for _ in range(composition.applied_large_deletes):
        target_id = target("synthetic_large", None)
        house.rest.configs["automation"][target_id] = large_automation(target_id)
        await applied(await house.delete_plan(target_id))

    house.rest.post_failure = HomeAssistantApiError(
        details={"status": 500, "provider_response_received": True}
    )
    try:
        for _ in range(composition.failed_applies):
            await applied(await house.update_plan(target()))
    finally:
        house.rest.post_failure = None

    # A dispatch the process never finished: the POST is cancelled in flight,
    # as a restart or a client disconnect leaves it.
    house.rest.post_failure = asyncio.CancelledError()
    try:
        for _ in range(composition.interrupted_applies):
            created = await house.update_plan(target())
            try:
                await applied(created)
            except asyncio.CancelledError:
                house.tick()
    finally:
        house.rest.post_failure = None

    for _ in range(composition.pending_large_deletes):
        target_id = target("synthetic_large", None)
        house.rest.configs["automation"][target_id] = large_automation(target_id)
        await house.delete_plan(target_id)
        house.tick()
    for _ in range(composition.approved_unapplied):
        created = await house.update_plan(target())
        await house.approve(created)
        house.tick()
    for _ in range(composition.pending):
        await house.update_plan(target())
        house.tick()


@dataclass
class HouseTemplate:
    """A built store on disk, plus the Core state to restore with it."""

    directory: tempfile.TemporaryDirectory
    state: CoreState

    @property
    def root(self) -> Path:
        return Path(self.directory.name)

    def copy_to(self, destination: Path) -> Path:
        shutil.copytree(self.root, destination)
        return destination

    async def open_copy(self, destination: Path, **options: Any) -> House:
        return await House.open(self.copy_to(destination), self.state, **options)

    def cleanup(self) -> None:
        self.directory.cleanup()


def house_template(composition: Composition = HOUSE) -> HouseTemplate:
    """Build once (synchronously, outside any running loop)."""

    directory = tempfile.TemporaryDirectory(prefix="hamcp738-house-")
    try:
        state = asyncio.run(build_house(Path(directory.name), composition))
    except BaseException:
        directory.cleanup()
        raise
    return HouseTemplate(directory, state)


_SHARED: dict[Composition, HouseTemplate] = {}


def shared_house_template(composition: Composition = HOUSE) -> HouseTemplate:
    """One build per process, shared by every module that asks for it.

    The house build takes about ten minutes, so every module in one process
    that asks for the same composition gets the same template. Callers copy it
    and never change it. Each caller's module or class teardown calls
    ``release_shared_house_template``: the CI shard runner fails a shard on
    scratch left when its tests finish, before ``atexit`` runs.
    """

    if composition not in _SHARED:
        _SHARED[composition] = house_template(composition)
    return _SHARED[composition]


def release_shared_house_template(composition: Composition = HOUSE) -> None:
    """Remove the shared template for ``composition`` now, if one was built."""

    template = _SHARED.pop(composition, None)
    if template is not None:
        template.cleanup()


@atexit.register
def _remove_shared() -> None:
    while _SHARED:
        _SHARED.popitem()[1].cleanup()


__all__ = [
    "CI_HOUSE",
    "Composition",
    "HOUSE",
    "House",
    "HouseRest",
    "HouseTemplate",
    "LARGE_DELETE_ACTIONS",
    "build_house",
    "house_template",
    "large_automation",
    "lifted_time_budgets",
    "release_shared_house_template",
    "shared_house_template",
]
