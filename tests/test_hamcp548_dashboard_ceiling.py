"""HAMCP-548: the dashboard ceiling is 55,000 bytes; plan-store bounds refuse by name.

2.12.0 decision sheet items A2 and A2a, approved by Josh as relayed by the
architect, 2026-11-28:

- A2: both dashboard byte caps (raw and resulting configuration) are
  55,000. A dashboard the cap admits reads back under the default 60,000-byte
  response limit. The 262,144-byte artifact bound is unchanged.
- A2a: three plan refusals that read as a bare, retryable storage error are
  named with their observed size and limit: the artifact's JSON nodes, its
  JSON depth and its bytes. One node count between them used to escape as an
  uncaught exception. A JSON node or depth bound that the planner hits is
  named with its limit too; the planner does not measure the count, so
  ``observed`` is omitted (the F3 contract's convention) and a closed note
  says so.

What the cap does not guarantee (A2): on a dashboard at the cap with all 256
allowed action findings, one plan that replaces a lot of content can be
refused by the plan store, by name, before any write; the same change made as
two plans goes through. The amount depends on the kind of finding: there is
no fixed worst kind. A2b: a dashboard with more than 256 risk findings
refuses by name before any write.

The three pre-read refusals (over the byte cap, over the node bound, over
the depth bound) are named with their observed size and limit (the follow-up
answer to the 2.12.0 decision sheet, approved by Josh as relayed by the
architect, 2026-11-28). Every other pre-read refusal stays unnamed.

Every test is plan-only against offline fakes; all data is synthetic.
"""

from __future__ import annotations

from copy import deepcopy
from dataclasses import fields, replace
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "hass_mcp_engineering_beta"))
sys.path.insert(0, str(Path(__file__).parent))

from ha_mcp_engineering.audit import AuditLogger  # noqa: E402
from ha_mcp_engineering.configuration import Settings  # noqa: E402
from ha_mcp_engineering.errors import ErrorCode, GovernanceError  # noqa: E402
from ha_mcp_engineering.f3_dashboard import errors as dashboard_errors  # noqa: E402
from ha_mcp_engineering.f3_dashboard.constants import (  # noqa: E402
    MAX_ARTIFACT_BYTES,
    MAX_JSON_DEPTH,
    MAX_JSON_NODES,
    MAX_RAW_CONFIG_BYTES,
    MAX_RESULT_CONFIG_BYTES,
    MAX_RISK_EVIDENCE_FINDINGS,
)
from ha_mcp_engineering.f3_dashboard.errors import (  # noqa: E402
    DashboardFoundationError,
    PatchCompilationError,
    PatchValidationError,
    ProviderAuthorityUnavailableError,
    RiskAnalysisError,
    json_bound_error,
)
from ha_mcp_engineering.f3_dashboard.gateway import (  # noqa: E402
    DashboardExecutionGateway,
)
from ha_mcp_engineering.f3_dashboard.raw_evidence import (  # noqa: E402
    build_raw_dashboard_evidence,
    is_preread_bound_refusal,
)
from ha_mcp_engineering.governance import service as governance_service  # noqa: E402
from ha_mcp_engineering.governance.service import (  # noqa: E402
    ChangeGovernanceService,
)
from ha_mcp_engineering.governance.storage import (  # noqa: E402
    ChangePlanRepository,
)
from ha_mcp_engineering.providers import upstream_dashboard  # noqa: E402
from ha_mcp_engineering.providers.upstream_dashboard import (  # noqa: E402
    UpstreamDashboardProvider,
)
from f3_dashboard_support import make_preread  # noqa: E402
import test_dashboard_update_mvp  # noqa: E402
from test_dashboard_update_mvp import (  # noqa: E402
    _DashboardGateway,
    _ExactProviderTransport,
    _UnusedConfigurationGateway,
    _unrelated_lifecycle_provider_identity,
)


ARTIFACT_STORAGE = "dashboard_artifact_storage_error"
INVALID_PATCH = "invalid_dashboard_patch"
INVALID_RAW = "invalid_raw_dashboard_evidence"
NOT_MEASURED = {"observed_status": "not_measured_at_plan_time"}

RETITLE = [
    {
        "operation_id": "retitle",
        "operation": "replace",
        "path": "/title",
        "value": "Renamed synthetic board",
    }
]
# The default MCP response limit the dashboard read-back must fit under.
DEFAULT_RESPONSE_LIMIT = next(
    field.default for field in fields(Settings) if field.name == "response_size_limit"
)

RENAME_VIEW = [
    {
        "operation_id": "rename-view",
        "operation": "replace",
        "path": "/views/0/title",
        "value": "Synthetic view renamed",
    }
]


def size(value) -> int:
    """The caps' measure: canonical JSON, ASCII-escaped."""

    return len(json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=True))


def walk(value) -> tuple[int, int]:
    """``(nodes, deepest)`` counted the way the shared JSON codec counts, unbounded."""

    nodes, deepest = 0, 0
    stack = [(value, 0)]
    while stack:
        current, depth = stack.pop()
        nodes += 1
        deepest = max(deepest, depth)
        if isinstance(current, list):
            stack.extend((item, depth + 1) for item in current)
        elif isinstance(current, dict):
            stack.extend((item, depth + 1) for item in current.values())
    return nodes, deepest


def board(cards: list) -> dict:
    return {
        "title": "Synthetic board",
        "views": [{"title": "Synthetic view", "path": "synthetic", "cards": cards}],
    }


def digits(count: int) -> dict:
    """A board whose node count grows by one per cell."""

    return board([{"type": "custom:synthetic-grid", "cells": [0] * count}])


def stacked(levels: int, *, extra: bool = False) -> dict:
    """A board whose depth grows by two per level."""

    card = {"type": "markdown", "content": "Synthetic"}
    if extra:
        # One level deeper than the plain stack at the same count.
        card["extra"] = {"note": "Synthetic"}
    for _ in range(levels):
        card = {"type": "vertical-stack", "cards": [card]}
    return board([card])


def long_key_board(*, key_chars: int = 600) -> dict:
    """64 action cards under one long key: a large artifact on a small board."""

    actions = [
        {
            "type": "button",
            "entity": f"switch.synthetic_outlet_{index:04d}",
            "tap_action": {"action": "more-info"},
            "hold_action": {"action": "none"},
        }
        for index in range(64)
    ]
    return board([{"type": "custom:synthetic-group", "k" * key_chars: actions}])


def note_board(cards: int, *, content: str = "Synthetic note text. " * 5) -> dict:
    return board(
        [{"type": "markdown", "title": "Synthetic note", "content": content} for _ in range(cards)]
    )


def exact_note_board(target: int) -> dict:
    """A board of short notes whose size is exactly ``target`` bytes.

    Each note stays short: the reviewed provider shortens one long string.
    """

    config = note_board(0)
    cards = config["views"][0]["cards"]
    index = 0
    while target - size(config) > 1_100:
        cards.append({"type": "markdown", "content": f"Synthetic note {index:04d} " + "x" * 900})
        index += 1
    last = {"type": "markdown", "content": f"Synthetic note {index:04d} "}
    cards.append(last)
    last["content"] += "x" * (target - size(config))
    assert size(config) == target, (size(config), target)
    return config


def replace_first_note(config: dict, *, grow: int = 0) -> list[dict]:
    """Replace the first note with a same-length (or ``grow`` longer) text."""

    current = config["views"][0]["cards"][0]["content"]
    return [
        {
            "operation_id": "rewrite-note",
            "operation": "replace",
            "path": "/views/0/cards/0/content",
            "value": "y" * (len(current) + grow),
        }
    ]


# The five finding kinds measured for A2: the action card the earlier runs used,
# and four perform-action buttons (tap and hold) of growing size.


def _perform(service: str, entity: str | None = None, *, confirm: bool = False) -> dict:
    action = {"action": "perform-action", "perform_action": service}
    if entity is not None:
        action["target"] = {"entity_id": entity}
    if confirm:
        action["confirmation"] = {"text": "Synthetic question"}
    return action


def _both(name: str, action: dict) -> dict:
    return {"type": "button", "name": name, "tap_action": action, "hold_action": action}


KINDS = {
    "more-info": lambda i: {
        "type": "button",
        "entity": f"switch.synthetic_outlet_{i:04d}",
        "tap_action": {"action": "more-info"},
        "hold_action": {"action": "none"},
    },
    "scene": lambda i: _both(
        f"Synthetic scene {i:04d}",
        _perform("scene.turn_on", f"scene.synthetic_scene_{i:04d}"),
    ),
    "script": lambda i: _both(
        f"Synthetic run {i:04d}", _perform(f"script.synthetic_routine_{i:04d}")
    ),
    "lock": lambda i: _both(
        f"Synthetic door {i:04d}",
        _perform("lock.unlock", f"lock.synthetic_door_{i:04d}", confirm=True),
    ),
    "long-action-name": lambda i: _both(
        f"Synthetic panel {i:04d}",
        _perform(
            "alarm_control_panel.alarm_arm_custom_bypass",
            f"alarm_control_panel.synthetic_panel_{i:04d}",
        ),
    ),
}
# The kind whose findings are largest: 43 characters of action name.
LONG_KIND = "long-action-name"
# (view, sections view, stack depth): the architect's two stated shapes.
STATED = (("sections", True, 4), ("flat", False, 6))


def stated_board(
    kind: str, sections: bool, depth: int, cards: int, pair: int, *, pad: bool = True
):
    """``cards`` action cards ``depth`` stacks deep, two ``pair``-byte notes, padded to the cap.

    Returns the board and the pointer of the list that holds the two notes.
    """

    actions = [KINDS[kind](index) for index in range(cards)]
    for _ in range(depth):
        actions = [{"type": "vertical-stack", "cards": actions}]
    outer = [
        {"type": "markdown", "content": "a" * pair},
        {"type": "markdown", "content": "b" * pair},
        *actions,
    ]
    view = {"title": "Synthetic view to name", "path": "synthetic"}
    pointer = "/views/0/cards"
    if sections:
        view["type"] = "sections"
        view["sections"] = [{"type": "grid", "cards": outer}]
        pointer = "/views/0/sections/0/cards"
    else:
        view["cards"] = outer
    config = {"title": "Synthetic board", "views": [view]}
    if size(config) > MAX_RAW_CONFIG_BYTES:
        return None, pointer
    if not pad:
        return config, pointer
    index = 0
    while MAX_RAW_CONFIG_BYTES - size(config) > 1_100:
        outer.append({"type": "markdown", "content": f"Synthetic filler {index:04d} " + "x" * 900})
        index += 1
    last = {"type": "markdown", "content": f"Synthetic filler {index:04d} "}
    if MAX_RAW_CONFIG_BYTES - size(config) > size(last) + 1:
        outer.append(last)
        last["content"] += "x" * (MAX_RAW_CONFIG_BYTES - size(config))
    return config, pointer


def replace_pair(pointer: str, pair: int, *, only: int | None = None) -> list[dict]:
    operations = [
        {
            "operation_id": f"replace-{index}",
            "operation": "replace",
            "path": f"{pointer}/{index}/content",
            "value": letter * pair,
        }
        for index, letter in ((0, "c"), (1, "d"))
    ]
    return operations if only is None else [operations[only]]


def findings_per_card(kind: str) -> int:
    # Tap and hold each give one finding; a confirmation adds one to each.
    return 4 if kind == "lock" else 2


class _ServiceHarness(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.root = Path(self.temporary.name)
        self.repository = ChangePlanRepository(self.root / "plans")
        self.artifacts = self.repository.root / "dashboard_artifacts"

    async def asyncTearDown(self):
        self.temporary.cleanup()

    def service_for(self, gateway) -> ChangeGovernanceService:
        return ChangeGovernanceService(
            self.repository,
            _UnusedConfigurationGateway(),
            AuditLogger(str(self.root / "audit.jsonl"), "test-access-secret"),
            dashboard_gateway=gateway,
            provider_identity_reader=_unrelated_lifecycle_provider_identity,
        )

    def fake(self, configuration: dict) -> _DashboardGateway:
        gateway = _DashboardGateway(version="9.2.0")
        gateway.configuration = deepcopy(configuration)
        return gateway

    async def create(self, gateway, operations):
        return await self.service_for(gateway).create_dashboard_update_plan(
            title="Synthetic dashboard change",
            description="Plan-only offline regression.",
            url_path="operations",
            patch_operations=operations,
            expiration_minutes=30,
        )

    def stored_artifacts(self) -> list[Path]:
        if not self.artifacts.exists():
            return []
        return sorted(self.artifacts.iterdir())

    async def plans(self, gateway, operations) -> dict:
        """Plan, and return the one artifact the plan stored, parsed."""

        created = await self.create(gateway, operations)
        self.assertIsNotNone(self.repository.get(created["plan_id"]))
        (artifact,) = self.stored_artifacts()
        self.assertEqual(artifact.name, f"{created['plan_id']}.json")
        return {"bytes": artifact.stat().st_size, "envelope": json.loads(artifact.read_bytes())}

    async def refuses(
        self, gateway, operations, *, writes: int = 0, chained: bool = False
    ) -> GovernanceError:
        with self.assertRaises(GovernanceError) as caught:
            await self.create(gateway, operations)
        refusal = caught.exception
        self.assertEqual(self.repository.list(), [])
        self.assertEqual(self.stored_artifacts(), [])
        self.assertEqual(gateway.write_count, writes)
        if not chained:
            self.assertIsNone(refusal.__cause__)
        return refusal

    def assert_named(self, refusal, *, constraint, stage, limit, observed=None, reason=None):
        expected = {
            "reason": reason or (ARTIFACT_STORAGE if stage == "artifact" else INVALID_PATCH),
            "dashboard_error_code": reason
            or (ARTIFACT_STORAGE if stage == "artifact" else INVALID_PATCH),
            "constraint": constraint,
            "stage": stage,
            "limit": limit,
        }
        if observed is None:
            expected.update(NOT_MEASURED)
        else:
            expected["observed"] = observed
        self.assertEqual(refusal.code, ErrorCode.CONFIGURATION_VALIDATION_FAILED)
        self.assertFalse(refusal.retryable)
        self.assertEqual(refusal.details, expected)
        text = json.dumps(refusal.details)
        for value in ("Synthetic", "synthetic", "cells", "xxxx"):
            self.assertNotIn(value, text)


class CeilingConstantTests(unittest.TestCase):
    def test_both_caps_are_55000_and_the_artifact_bound_is_unchanged(self):
        self.assertEqual(MAX_RAW_CONFIG_BYTES, 55_000)
        self.assertEqual(MAX_RESULT_CONFIG_BYTES, 55_000)
        self.assertEqual(MAX_ARTIFACT_BYTES, 262_144)
        self.assertEqual(MAX_RISK_EVIDENCE_FINDINGS, 256)

    def test_the_cap_reads_back_under_the_default_response_limit(self):
        # The provider reserves room for its envelope; the cap must leave it.
        self.assertEqual(DEFAULT_RESPONSE_LIMIT, 60_000)
        self.assertLess(MAX_RAW_CONFIG_BYTES, DEFAULT_RESPONSE_LIMIT)


class ArtifactNodeBoundTests(_ServiceHarness):
    """The artifact's JSON node bound, measured before anything is stored."""

    # The last cell count whose artifact holds exactly the node bound.
    AT_BOUND = 4_900

    async def test_an_artifact_at_the_node_bound_stores(self):
        stored = await self.plans(self.fake(digits(self.AT_BOUND)), RETITLE)
        self.assertEqual(walk(stored["envelope"])[0], MAX_JSON_NODES)

    async def test_an_artifact_over_the_node_bound_refuses_by_name(self):
        # The payload holds the board twice (before and after), so each cell
        # adds two nodes. At 4,904 cells the payload itself passes the bound
        # and its hash escaped as an uncaught exception before HAMCP-548.
        for cells in (self.AT_BOUND + 1, self.AT_BOUND + 3, self.AT_BOUND + 4):
            with self.subTest(cells=cells):
                gateway = self.fake(digits(cells))
                refusal = await self.refuses(gateway, RETITLE)
                self.assert_named(
                    refusal,
                    constraint="artifact_json_nodes",
                    stage="artifact",
                    observed=MAX_JSON_NODES + 2 * (cells - self.AT_BOUND),
                    limit=MAX_JSON_NODES,
                )
                self.assertEqual(gateway.preread_count, 1)

    async def test_one_node_over_the_bound_refuses_by_name(self):
        # Adding one key to the card adds one node to the result only: an
        # odd count, so the bound itself is what refuses, not a step of two.
        add_note = [
            {
                "operation_id": "add-note",
                "operation": "add",
                "path": "/views/0/cards/0/note",
                "value": "n",
            }
        ]
        stored = await self.plans(self.fake(digits(self.AT_BOUND - 4)), add_note)
        self.assertEqual(walk(stored["envelope"])[0], MAX_JSON_NODES - 1)
        self.repository = ChangePlanRepository(self.root / "one-over")
        self.artifacts = self.repository.root / "dashboard_artifacts"
        refusal = await self.refuses(self.fake(digits(self.AT_BOUND - 3)), add_note)
        self.assert_named(
            refusal,
            constraint="artifact_json_nodes",
            stage="artifact",
            observed=MAX_JSON_NODES + 1,
            limit=MAX_JSON_NODES,
        )

    async def test_a_store_measurement_failure_is_the_bare_storage_error(self):
        # Anything else the store would refuse while hashing or encoding
        # the artifact keeps the store's own retryable storage error.
        for name in ("engineering_sha256", "canonical_json_bytes"):
            with self.subTest(failing=name):
                self.repository = ChangePlanRepository(self.root / f"fails-{name}")
                self.artifacts = self.repository.root / "dashboard_artifacts"
                with patch.object(
                    governance_service,
                    name,
                    side_effect=PatchValidationError("synthetic"),
                ):
                    refusal = await self.refuses(self.fake(digits(10)), RETITLE)
                self.assertEqual(refusal.code, ErrorCode.CHANGE_PLAN_STORAGE_ERROR)
                self.assertNotIn("constraint", refusal.details)


class ArtifactDepthBoundTests(_ServiceHarness):
    async def test_an_artifact_at_the_depth_bound_stores(self):
        stored = await self.plans(self.fake(stacked(20)), RETITLE)
        self.assertEqual(walk(stored["envelope"])[1], MAX_JSON_DEPTH)

    async def test_an_artifact_over_the_depth_bound_refuses_by_name(self):
        # One level deeper than the board above: the planner admits it, the
        # artifact does not.
        refusal = await self.refuses(self.fake(stacked(20, extra=True)), RETITLE)
        self.assert_named(
            refusal,
            constraint="artifact_json_depth",
            stage="artifact",
            observed=MAX_JSON_DEPTH + 1,
            limit=MAX_JSON_DEPTH,
        )

    async def test_one_level_shallower_stores(self):
        stored = await self.plans(self.fake(stacked(19, extra=True)), RETITLE)
        self.assertEqual(walk(stored["envelope"])[1], MAX_JSON_DEPTH - 1)


class ArtifactByteBoundTests(_ServiceHarness):
    # Non-ASCII text: its stored (UTF-8) size differs from both its character
    # count and its ASCII-escaped size.
    BOARD = note_board(6, content="Synthetic café ☃ note. " * 4)

    async def measured(self) -> int:
        stored = await self.plans(self.fake(self.BOARD), RETITLE)
        encoded = json.dumps(
            stored["envelope"], sort_keys=True, separators=(",", ":"), ensure_ascii=False
        ).encode("utf-8")
        self.assertEqual(stored["bytes"], len(encoded))
        self.assertLess(len(encoded.decode("utf-8")), stored["bytes"])
        self.assertGreater(
            len(json.dumps(stored["envelope"], sort_keys=True, separators=(",", ":"))),
            stored["bytes"],
        )
        for path in self.stored_artifacts():
            path.unlink()
        return stored["bytes"]

    async def test_the_byte_bound_is_exact(self):
        artifact_bytes = await self.measured()
        with patch.object(governance_service, "MAX_ARTIFACT_BYTES", artifact_bytes):
            await self.plans(self.fake(self.BOARD), RETITLE)
        for path in self.stored_artifacts():
            path.unlink()
        self.repository = ChangePlanRepository(self.root / "second-plans")
        self.artifacts = self.repository.root / "dashboard_artifacts"
        with patch.object(governance_service, "MAX_ARTIFACT_BYTES", artifact_bytes - 1):
            refusal = await self.refuses(self.fake(self.BOARD), RETITLE)
        self.assert_named(
            refusal,
            constraint="artifact_bytes",
            stage="artifact",
            observed=artifact_bytes,
            limit=artifact_bytes - 1,
        )

    async def test_a_large_artifact_on_a_small_board_refuses_by_name(self):
        config = long_key_board()
        self.assertLess(size(config), MAX_RAW_CONFIG_BYTES // 2)
        refusal = await self.refuses(self.fake(config), RETITLE)
        self.assertEqual(refusal.details["constraint"], "artifact_bytes")
        self.assertGreater(refusal.details["observed"], MAX_ARTIFACT_BYTES)
        self.assert_named(
            refusal,
            constraint="artifact_bytes",
            stage="artifact",
            observed=refusal.details["observed"],
            limit=MAX_ARTIFACT_BYTES,
        )

    async def test_the_store_still_refuses_what_the_plan_gate_missed(self):
        # Defense in depth: the store keeps its own bound and its old,
        # unnamed refusal.
        with patch.object(governance_service, "MAX_ARTIFACT_BYTES", 10**9):
            with patch.object(
                governance_service.DashboardArtifactStore,
                "create",
                side_effect=dashboard_errors.ArtifactStorageError("synthetic"),
            ):
                refusal = await self.refuses(self.fake(self.BOARD), RETITLE)
        self.assertEqual(refusal.code, ErrorCode.CHANGE_PLAN_STORAGE_ERROR)
        self.assertEqual(refusal.details, {})


class PlanningJsonBoundTests(_ServiceHarness):
    """A JSON node or depth bound the planner hits, named with its limit."""

    async def test_a_board_over_the_planning_node_bound_names_it(self):
        for cells in (4_905, 6_000):
            with self.subTest(cells=cells):
                refusal = await self.refuses(self.fake(digits(cells)), RETITLE)
                self.assert_named(
                    refusal,
                    constraint="planning_json_nodes",
                    stage="planning",
                    limit=MAX_JSON_NODES,
                )
                self.assertNotIn("observed", refusal.details)

    async def test_a_board_over_the_planning_depth_bound_names_it(self):
        refusal = await self.refuses(self.fake(stacked(21)), RETITLE)
        self.assert_named(
            refusal,
            constraint="planning_json_depth",
            stage="planning",
            limit=MAX_JSON_DEPTH,
        )
        self.assertNotIn("observed", refusal.details)


def _all_foundation_errors() -> list[type[DashboardFoundationError]]:
    found, pending = [], [DashboardFoundationError]
    while pending:
        current = pending.pop()
        found.append(current)
        pending.extend(current.__subclasses__())
    return sorted(set(found), key=lambda cls: cls.__qualname__)


class UnchangedPlannerMappingTests(_ServiceHarness):
    """Every planner failure the new branch does not name maps as before."""

    async def mapped(self, error: BaseException, *, chained: bool = False) -> GovernanceError:
        async def planner(**_kwargs):
            raise error

        with patch.object(governance_service, "build_dashboard_update", planner):
            return await self.refuses(self.fake(note_board(2)), RETITLE, chained=chained)

    async def test_every_error_kind_without_a_json_bound_maps_as_before(self):
        kinds = _all_foundation_errors()
        self.assertGreaterEqual(len(kinds), 14)
        for kind in kinds:
            with self.subTest(kind=kind.__qualname__):
                refusal = await self.mapped(kind("Synthetic refusal"))
                if issubclass(kind, RiskAnalysisError):
                    self.assertEqual(refusal.code, ErrorCode.CONFIGURATION_VALIDATION_FAILED)
                    self.assertEqual(
                        refusal.details,
                        {"reason": kind.code, "dashboard_error_code": kind.code},
                    )
                elif issubclass(kind, ProviderAuthorityUnavailableError):
                    self.assertEqual(refusal.code, ErrorCode.PROVIDER_UNAVAILABLE)
                    self.assertEqual(
                        refusal.details, {"reason": "dashboard_provider_not_admitted"}
                    )
                else:
                    self.assertEqual(refusal.code, ErrorCode.CONFIGURATION_VALIDATION_FAILED)
                    self.assertEqual(refusal.details, {"reason": kind.code})

    async def test_a_compiler_limit_keeps_its_own_diagnostic(self):
        # A compiler limit that also carries the codec's bound stays a
        # compiler-limit refusal, with its own constraint.
        for kind, constraint in (
            (PatchValidationError, "value_json_nodes"),
            (PatchCompilationError, "result_config_bytes"),
        ):
            stage = "validation" if kind is PatchValidationError else "compilation"
            error = kind("Synthetic", constraint=constraint, stage=stage, limit=7, observed=9)
            error.json_bound = ("nodes", 7)
            with self.subTest(constraint=constraint):
                refusal = await self.mapped(error)
                self.assertEqual(
                    refusal.details,
                    {
                        "reason": kind.code,
                        "dashboard_error_code": kind.code,
                        "constraint": constraint,
                        "stage": stage,
                        "limit": 7,
                        "observed": 9,
                    },
                )
        error = json_bound_error("Synthetic", bound="nodes", limit=7)
        error.constraint, error.stage, error.limit = "result_json_nodes", "compilation", 7
        refusal = await self.mapped(error)
        self.assertEqual(refusal.details["constraint"], "result_json_nodes")

    async def test_only_a_reviewed_codec_bound_is_named(self):
        for bound in (("width", 7), ("nodes", "7"), ("nodes", True), ("nodes", -1), ("nodes",)):
            with self.subTest(bound=bound):
                error = PatchValidationError("Synthetic")
                error.json_bound = bound
                refusal = await self.mapped(error)
                self.assertEqual(refusal.details, {"reason": INVALID_PATCH})
        # Only a patch validation error carries the codec's bound.
        error = PatchCompilationError("Synthetic")
        error.json_bound = ("nodes", 7)
        refusal = await self.mapped(error)
        self.assertEqual(refusal.details, {"reason": "dashboard_patch_compilation_failed"})

    async def test_the_named_limit_is_the_one_the_codec_hit(self):
        for bound, constraint in (("nodes", "planning_json_nodes"), ("depth", "planning_json_depth")):
            with self.subTest(bound=bound):
                refusal = await self.mapped(json_bound_error("Synthetic", bound=bound, limit=7))
                self.assert_named(refusal, constraint=constraint, stage="planning", limit=7)

    async def test_any_other_exception_is_unchanged(self):
        refusal = await self.mapped(RuntimeError("synthetic"), chained=True)
        self.assertEqual(refusal.code, ErrorCode.OPERATIONAL_PROVIDER_UNAVAILABLE)
        self.assertEqual(refusal.details, {"reason": "dashboard_provider_identity_unavailable"})


class _RealProviderHarness(_ServiceHarness):
    """The reviewed provider and execution gateway over the offline transport."""

    async def asyncSetUp(self):
        await super().asyncSetUp()
        self.transport = _ExactProviderTransport(version="9.2.0")
        self.provider = UpstreamDashboardProvider()
        self.provider._transport = self.transport
        self.limit = DEFAULT_RESPONSE_LIMIT

    def gateway(self, configuration: dict, *, limit: int | None = None):
        self.transport.configuration = deepcopy(configuration)
        gateway = DashboardExecutionGateway(self.provider, response_limit=limit or self.limit)
        gateway.write_count = 0  # nothing below may write
        return gateway

    async def read_measure(self, configuration: dict) -> int:
        saved = self.transport.configuration
        self.transport.configuration = deepcopy(configuration)
        try:
            result = await self.provider.get_dashboard_config(
                url_path="operations", force_reload=True, response_limit=1_000_000
            )
        finally:
            self.transport.configuration = saved
        self.assertEqual(result.completeness, "complete")
        return result.data["estimated_serialized_size"]

    def tearDown(self):
        self.assertEqual(self.transport.write_count, 0)
        self.assertEqual(self.transport.guide_count, 0)


class RealProviderCeilingTests(_RealProviderHarness):
    async def test_a_dashboard_at_the_cap_plans_at_the_default_limit(self):
        current = exact_note_board(MAX_RAW_CONFIG_BYTES)
        operations = replace_first_note(current)
        resulting = deepcopy(current)
        resulting["views"][0]["cards"][0]["content"] = operations[0]["value"]
        self.assertEqual(size(resulting), MAX_RESULT_CONFIG_BYTES)
        read_back = await self.read_measure(resulting)
        self.assertLessEqual(read_back, self.limit)
        created = await self.create(self.gateway(current), operations)
        self.assertIsNotNone(self.repository.get(created["plan_id"]))

    async def test_one_byte_over_the_result_cap_refuses_by_name(self):
        current = exact_note_board(MAX_RAW_CONFIG_BYTES)
        refusal = await self.refuses(
            self.gateway(current), replace_first_note(current, grow=1)
        )
        self.assert_named(
            refusal,
            constraint="result_config_bytes",
            stage="compilation",
            observed=MAX_RESULT_CONFIG_BYTES + 1,
            limit=MAX_RESULT_CONFIG_BYTES,
            reason="dashboard_patch_compilation_failed",
        )

    async def test_the_read_back_bound_still_applies_at_the_cap(self):
        # HAMCP-273 (the PR #547 comparison): a result at the cap whose
        # read-back is one byte over the limit refuses; at the limit, plans.
        # The pre-read is smaller than the result, so the pre-read's own
        # limit check is not what refuses.
        current = exact_note_board(MAX_RAW_CONFIG_BYTES - 100)
        operations = replace_first_note(current, grow=100)
        resulting = deepcopy(current)
        resulting["views"][0]["cards"][0]["content"] = operations[0]["value"]
        self.assertEqual(size(resulting), MAX_RESULT_CONFIG_BYTES)
        read_back = await self.read_measure(resulting)
        self.assertLess(await self.read_measure(current), read_back - 1)
        refusal = await self.refuses(self.gateway(current, limit=read_back - 1), operations)
        self.assertEqual(refusal.code, ErrorCode.UPSTREAM_DASHBOARD_RESPONSE_TOO_LARGE)
        self.assertEqual(
            refusal.details,
            {
                "reason": "dashboard_read_back_exceeds_response_limit",
                "estimated_serialized_size": read_back,
                "response_limit": read_back - 1,
            },
        )
        created = await self.create(self.gateway(current, limit=read_back), operations)
        self.assertIsNotNone(self.repository.get(created["plan_id"]))


class PrereadRefusalTests(_RealProviderHarness):
    """The three pre-read bounds refuse by name, with observed and limit.

    The offline transport hashes with the bounded codec; the reviewed
    provider's own hash is unbounded, so these cases use it.
    """

    async def refusal_of(self, configuration: dict) -> GovernanceError:
        with patch.object(
            test_dashboard_update_mvp,
            "upstream_config_hash",
            upstream_dashboard._upstream_config_hash,
        ):
            return await self.refuses(self.gateway(configuration, limit=1_000_000), RETITLE)

    async def outcome_of(self, configuration: dict) -> dict:
        """The refusal's details, or ``{}`` when the plan stored."""

        with patch.object(
            test_dashboard_update_mvp,
            "upstream_config_hash",
            upstream_dashboard._upstream_config_hash,
        ):
            try:
                await self.create(self.gateway(configuration, limit=1_000_000), RETITLE)
            except GovernanceError as exc:
                return exc.details
        return {}

    def assert_preread(self, refusal, *, constraint, observed, limit):
        self.assert_named(
            refusal,
            constraint=constraint,
            stage="preread",
            observed=observed,
            limit=limit,
            reason=INVALID_RAW,
        )

    async def test_over_the_raw_cap(self):
        for over in (1, 2_000):
            with self.subTest(over=over):
                refusal = await self.refusal_of(exact_note_board(MAX_RAW_CONFIG_BYTES + over))
                self.assert_preread(
                    refusal,
                    constraint="raw_config_bytes",
                    observed=MAX_RAW_CONFIG_BYTES + over,
                    limit=MAX_RAW_CONFIG_BYTES,
                )

    async def test_at_the_raw_cap_the_preread_passes(self):
        current = exact_note_board(MAX_RAW_CONFIG_BYTES)
        created = await self.create(self.gateway(current), replace_first_note(current))
        self.assertIsNotNone(self.repository.get(created["plan_id"]))

    async def test_over_the_node_bound(self):
        base = walk(digits(0))[0]
        for over in (1, 2, 100):
            config = digits(MAX_JSON_NODES - base + over)
            self.assertEqual(walk(config)[0], MAX_JSON_NODES + over)
            with self.subTest(over=over):
                refusal = await self.refusal_of(config)
                self.assert_preread(
                    refusal,
                    constraint="raw_json_nodes",
                    observed=MAX_JSON_NODES + over,
                    limit=MAX_JSON_NODES,
                )

    async def test_at_the_node_bound_the_preread_passes(self):
        config = digits(MAX_JSON_NODES - walk(digits(0))[0])
        self.assertEqual(walk(config)[0], MAX_JSON_NODES)
        details = await self.outcome_of(config)
        # A later bound refuses this board; the pre-read is not what refuses.
        self.assertNotEqual(details.get("stage"), "preread")
        self.assertNotEqual(details.get("reason"), INVALID_RAW)

    async def test_over_the_depth_bound(self):
        for levels, extra in ((22, False), (24, False), (30, True)):
            config = stacked(levels, extra=extra)
            deepest = walk(config)[1]
            self.assertGreater(deepest, MAX_JSON_DEPTH)
            with self.subTest(depth=deepest):
                refusal = await self.refusal_of(config)
                self.assert_preread(
                    refusal,
                    constraint="raw_json_depth",
                    observed=deepest,
                    limit=MAX_JSON_DEPTH,
                )
        self.assertEqual(walk(stacked(22))[1], MAX_JSON_DEPTH + 1)

    async def test_at_the_depth_bound_the_preread_passes(self):
        config = stacked(21, extra=True)
        self.assertEqual(walk(config)[1], MAX_JSON_DEPTH)
        details = await self.outcome_of(config)
        self.assertNotEqual(details.get("stage"), "preread")
        self.assertNotEqual(details.get("reason"), INVALID_RAW)

    async def test_over_both_bounds_reports_the_node_bound(self):
        # Whichever bound the codec meets first, the node bound is named.
        grid = {"type": "custom:synthetic-grid", "cells": [0] * MAX_JSON_NODES}
        deep = stacked(22)
        for first in ("grid", "stack"):
            config = deepcopy(deep)
            cards = config["views"][0]["cards"]
            if first == "grid":
                cards.insert(0, deepcopy(grid))
            else:
                cards.append(deepcopy(grid))
            nodes, deepest = walk(config)
            self.assertGreater(deepest, MAX_JSON_DEPTH)
            with self.subTest(first=first):
                refusal = await self.refusal_of(config)
                self.assert_preread(
                    refusal,
                    constraint="raw_json_nodes",
                    observed=nodes,
                    limit=MAX_JSON_NODES,
                )

    async def test_at_the_node_bound_and_over_the_depth_bound_names_depth(self):
        config = stacked(22)
        # A grid card is three nodes (card, type, cells) plus one per cell.
        cells = MAX_JSON_NODES - walk(config)[0] - 3
        config["views"][0]["cards"].append(
            {"type": "custom:synthetic-grid", "cells": [0] * cells}
        )
        self.assertEqual(walk(config), (MAX_JSON_NODES, MAX_JSON_DEPTH + 1))
        refusal = await self.refusal_of(config)
        self.assert_preread(
            refusal,
            constraint="raw_json_depth",
            observed=MAX_JSON_DEPTH + 1,
            limit=MAX_JSON_DEPTH,
        )


class PrereadUnnamedTests(unittest.TestCase):
    """Every other pre-read refusal stays unnamed raw evidence."""

    URL = "synthetic-dashboard"

    def refusal_of(self, configuration) -> DashboardFoundationError:
        # The fixture hashes with the bounded codec, so build it small and
        # put the configuration under test in place afterwards.
        preread = replace(make_preread(board([])), configuration=configuration)
        with self.assertRaises(DashboardFoundationError) as caught:
            build_raw_dashboard_evidence(preread, requested_url_path=self.URL)
        return caught.exception

    def assert_unnamed(self, refusal):
        self.assertEqual(refusal.code, INVALID_RAW)
        self.assertFalse(is_preread_bound_refusal(refusal))
        self.assertEqual(
            refusal.diagnostic_details(),
            {"reason": INVALID_RAW, "dashboard_error_code": INVALID_RAW},
        )

    def test_a_shared_container_over_the_bound_stays_unnamed(self):
        # Shared containers are counted once per reference by the codec;
        # such a value is not exact JSON data.
        cells = [0] * (MAX_JSON_NODES // 2)
        config = board([{"type": "custom:synthetic-grid", "a": cells, "b": cells}])
        self.assert_unnamed(self.refusal_of(config))

    def test_a_cyclic_configuration_stays_unnamed(self):
        config = board([])
        config["views"][0]["cards"].append(config)
        self.assert_unnamed(self.refusal_of(config))

    def test_non_json_values_stay_unnamed(self):
        for value in (float("nan"), float("inf"), object(), {1: "synthetic"}):
            with self.subTest(value=type(value).__name__):
                config = board([{"type": "markdown", "content": value}])
                self.assert_unnamed(self.refusal_of(config))

    def test_a_non_json_value_before_the_node_bound_stays_unnamed(self):
        # The codec reaches the non-finite number first, so its refusal is
        # not a bound refusal, although the whole value is over the bound.
        config = board(
            [
                {"type": "markdown", "content": float("nan")},
                {"type": "custom:synthetic-grid", "cells": [0] * MAX_JSON_NODES},
            ]
        )
        self.assertGreater(walk(config)[0], MAX_JSON_NODES)
        self.assert_unnamed(self.refusal_of(config))

    def test_a_named_refusal_carries_only_fixed_tokens_and_counts(self):
        config = digits(MAX_JSON_NODES)
        refusal = self.refusal_of(config)
        self.assertTrue(is_preread_bound_refusal(refusal))
        details = refusal.diagnostic_details()
        self.assertEqual(
            details,
            {
                "reason": INVALID_RAW,
                "dashboard_error_code": INVALID_RAW,
                "constraint": "raw_json_nodes",
                "observed": walk(config)[0],
                "limit": MAX_JSON_NODES,
                "stage": "preread",
            },
        )

    def test_only_a_complete_named_preread_refusal_is_projected(self):
        named = dict(constraint="raw_json_nodes", observed=3, limit=2, stage="preread")
        self.assertTrue(is_preread_bound_refusal(dashboard_errors.RawEvidenceError(**named)))
        for changed in (
            {"stage": "planning"},
            {"constraint": "result_config_bytes"},
            {"observed": None},
            {"limit": None},
        ):
            with self.subTest(changed=changed):
                self.assertFalse(
                    is_preread_bound_refusal(
                        dashboard_errors.RawEvidenceError(**{**named, **changed})
                    )
                )
        self.assertFalse(is_preread_bound_refusal(PatchValidationError(**named)))


class StatedShapeTests(_ServiceHarness):
    """A2's class test at the stated shapes, with all 256 action findings."""

    def shape(self, kind, sections, depth, pair):
        cards = MAX_RISK_EVIDENCE_FINDINGS // findings_per_card(kind)
        config, pointer = stated_board(kind, sections, depth, cards, pair)
        self.assertIsNotNone(config, "the stated shape does not fit under the cap")
        self.assertGreater(size(config), MAX_RAW_CONFIG_BYTES - 1_200)
        self.assertLessEqual(size(config), MAX_RAW_CONFIG_BYTES)
        return config, pointer

    def fresh(self, label: str):
        self.repository = ChangePlanRepository(self.root / label)
        self.artifacts = self.repository.root / "dashboard_artifacts"

    async def test_a_one_field_edit_stores_for_every_kind(self):
        for kind in KINDS:
            for view, sections, depth in STATED:
                with self.subTest(kind=kind, view=view):
                    self.fresh(f"one-{kind}-{view}")
                    config, _ = self.shape(kind, sections, depth, 0)
                    created = await self.create(self.fake(config), RENAME_VIEW)
                    plan = self.repository.get(created["plan_id"])
                    self.assertIsNotNone(plan)

    def room(self, kind, sections, depth) -> int:
        """The largest pair of notes the cap leaves beside the action cards."""

        cards = MAX_RISK_EVIDENCE_FINDINGS // findings_per_card(kind)
        bare, _ = stated_board(kind, sections, depth, cards, 0, pad=False)
        self.assertIsNotNone(bare)
        return (MAX_RAW_CONFIG_BYTES - size(bare)) // 2

    async def test_a_pair_of_6000_bytes_stores_for_every_kind_with_room(self):
        for kind in KINDS:
            if kind == LONG_KIND:
                continue
            for view, sections, depth in STATED:
                with self.subTest(kind=kind, view=view):
                    self.fresh(f"pair-{kind}-{view}")
                    self.assertGreaterEqual(self.room(kind, sections, depth), 6_000)
                    config, pointer = self.shape(kind, sections, depth, 6_000)
                    created = await self.create(self.fake(config), replace_pair(pointer, 6_000))
                    self.assertIsNotNone(self.repository.get(created["plan_id"]))

    async def test_there_is_no_fixed_worst_kind(self):
        # The kind with the largest findings leaves less than a 6,000-byte
        # pair of room under the cap, and the largest pair that fits stores:
        # the cap binds first.  A kind with smaller findings leaves more room,
        # and the largest pair that fits is refused by the store, by name.
        for view, sections, depth in STATED:
            with self.subTest(kind=LONG_KIND, view=view):
                self.fresh(f"long-{view}")
                pair = self.room(LONG_KIND, sections, depth)
                self.assertLess(pair, 6_000)
                config, pointer = self.shape(LONG_KIND, sections, depth, pair)
                created = await self.create(self.fake(config), replace_pair(pointer, pair))
                self.assertIsNotNone(self.repository.get(created["plan_id"]))
            with self.subTest(kind="scene", view=view):
                self.fresh(f"scene-{view}")
                pair = self.room("scene", sections, depth)
                config, pointer = self.shape("scene", sections, depth, pair)
                refusal = await self.refuses(self.fake(config), replace_pair(pointer, pair))
                observed = refusal.details.get("observed")
                self.assertIsInstance(observed, int)
                self.assertGreater(observed, MAX_ARTIFACT_BYTES)
                self.assert_named(
                    refusal,
                    constraint="artifact_bytes",
                    stage="artifact",
                    observed=observed,
                    limit=MAX_ARTIFACT_BYTES,
                )

    async def test_a_change_the_store_refuses_goes_through_as_two_plans(self):
        config, pointer = self.shape("lock", True, 4, 7_500)
        gateway = self.fake(config)
        refusal = await self.refuses(gateway, replace_pair(pointer, 7_500))
        self.assertEqual(refusal.details["constraint"], "artifact_bytes")
        self.fresh("first")
        first = await self.create(gateway, replace_pair(pointer, 7_500, only=0))
        self.assertIsNotNone(self.repository.get(first["plan_id"]))
        # The second plan starts from the first one's result.
        after_first = deepcopy(config)
        after_first["views"][0]["sections"][0]["cards"][0]["content"] = "c" * 7_500
        self.assertEqual(size(after_first), size(config))
        self.fresh("second")
        second = await self.create(self.fake(after_first), replace_pair(pointer, 7_500, only=1))
        self.assertIsNotNone(self.repository.get(second["plan_id"]))

    async def test_more_than_256_findings_refuses_by_name(self):
        # A2b: such a dashboard cannot be changed at all, even a rename.
        cards = MAX_RISK_EVIDENCE_FINDINGS + 1
        config = board([KINDS["more-info"](index) for index in range(cards)])
        refusal = await self.refuses(self.fake(config), RENAME_VIEW)
        self.assertEqual(refusal.code, ErrorCode.CONFIGURATION_VALIDATION_FAILED)
        self.assertEqual(refusal.details["reason"], "dashboard_risk_analysis_failed")
        self.assertEqual(refusal.details["constraint"], "risk_evidence_findings")
        self.assertEqual(refusal.details["limit"], MAX_RISK_EVIDENCE_FINDINGS)


if __name__ == "__main__":
    unittest.main()
