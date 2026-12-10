"""Synthetic-only helpers for the isolated F3-B dashboard tests."""

from __future__ import annotations

import asyncio
from copy import deepcopy
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
import json
from pathlib import Path
import sys
from typing import Any


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "hass_mcp_engineering_beta"))

from ha_mcp_engineering.f3_dashboard.constants import (  # noqa: E402
    MAX_RESULT_CONFIG_BYTES,
)
from ha_mcp_engineering.f3_dashboard.identity import (  # noqa: E402
    build_operational_identity,
    build_provider_authority,
)
from ha_mcp_engineering.f3_dashboard.json_codec import (  # noqa: E402
    engineering_sha256,
    upstream_config_hash,
)
from ha_mcp_engineering.f3_dashboard.models import (
    DashboardInventoryRow,
    DashboardPreread,
    DashboardUpdateProposal,
)
from ha_mcp_engineering.f3_dashboard.planning import create_dashboard_update_plan
from ha_mcp_engineering.f3_dashboard.constants import (
    NATIVE_READ_CONTRACT_MODEL,
    PROTOCOL_VERSION,
)
from ha_mcp_engineering.f3_dashboard.identity import NATIVE_PROVIDER_SLUG
from ha_mcp_engineering.f3_dashboard.provider import (
    SETTER_PROFILE_ID,
    getter_contract_hash,
    native_runtime_evidence,
    provider_contract_hash,
)


FIXTURE = Path(__file__).parent / "fixtures" / "f3_dashboard" / "storage_dashboard.json"


def load_dashboard() -> dict[str, Any]:
    return json.loads(FIXTURE.read_text(encoding="utf-8"))


def load_home_dashboard() -> dict[str, Any]:
    return json.loads(
        (FIXTURE.parent / "home_dashboard_existing.json").read_text(encoding="utf-8")
    )


def home_dashboard_patch_operations() -> list[dict[str, Any]]:
    return json.loads(
        (FIXTURE.parent / "home_dashboard_patch.json").read_text(encoding="utf-8")
    )


def make_preread(
    configuration: dict[str, Any] | None = None,
    *,
    url_path: str = "synthetic-dashboard",
    version: str = "2026.12.0",
    mode: str = "storage",
    completeness: str = "complete",
    configuration_returned: bool = True,
    sanitized: bool = False,
    truncated: bool = False,
    config_hash: str | None = None,
) -> DashboardPreread:
    """A native (HAMCP-641) preread; ``version`` is the observed Core release."""

    config = deepcopy(configuration if configuration is not None else load_dashboard())
    contract = NATIVE_READ_CONTRACT_MODEL
    compatibility = SETTER_PROFILE_ID
    authority = build_provider_authority(
        provider_slug=NATIVE_PROVIDER_SLUG,
        upstream_version=version,
        compatibility_entry=compatibility,
        contract_family=contract,
        getter_contract_hash=getter_contract_hash(),
        setter_contract_hash=provider_contract_hash(),
    )
    upstream_hash = config_hash or upstream_config_hash(config)
    operational_identity = build_operational_identity(
        authority,
        target_url_path=url_path,
        storage_mode="storage",
        baseline_upstream_config_hash=upstream_hash,
        baseline_engineering_sha256=engineering_sha256(config),
    )
    return DashboardPreread(
        inventory=(DashboardInventoryRow(url_path=url_path, mode=mode),),
        canonical_url_path=url_path,
        configuration=config,
        config_hash=upstream_hash,
        completeness=completeness,
        configuration_returned=configuration_returned,
        sanitized=sanitized,
        truncated=truncated,
        preread_at="2026-08-04T12:00:00+00:00",
        upstream_version=version,
        protocol_version=PROTOCOL_VERSION,
        compatibility_entry=compatibility,
        dashboard_contract_model=contract,
        operational_identity=operational_identity,
    )


class FakeExactReader:
    def __init__(self, preread: DashboardPreread) -> None:
        self.value = preread
        self.preread_count = 0
        self.mutation_count = 0

    async def preread(self, *, url_path: str) -> DashboardPreread:
        self.preread_count += 1
        return self.value


async def make_proposal(
    *,
    preread: DashboardPreread | None = None,
    operations: list[dict[str, Any]] | None = None,
    artifact_store: Any = None,
    url_path: str = "synthetic-dashboard",
    plan_id: str = "plan000000000001",
) -> tuple[DashboardUpdateProposal, FakeExactReader]:
    exact = preread or make_preread(url_path=url_path)
    reader = FakeExactReader(exact)
    proposal = await create_dashboard_update_plan(
        reader=reader,
        url_path=url_path,
        operations=operations
        or [
            {
                "operation_id": "rename-title",
                "operation": "replace",
                "path": "/title",
                "value": "Synthetic F3 dashboard updated",
            }
        ],
        title="Synthetic dashboard update",
        description="Offline fixture-only plan.",
        expiration_minutes=30,
        requested_by="test.operator",
        provider_evidence=native_runtime_evidence(exact.upstream_version),
        authoritative_provider_slug=NATIVE_PROVIDER_SLUG,
        artifact_store=artifact_store,
        now=datetime(2026, 8, 4, 12, 5, tzinfo=timezone.utc),
        plan_id=plan_id,
    )
    return proposal, reader


# HAMCP-143: one synthetic boundary pair per publicly reachable compiler
# limit.  Every case carries a private marker in its keys, paths or values so
# tests can prove the refusal diagnostics never echo caller or dashboard data.
PRIVATE_KEY = "synthetic_private_marker"
PRIVATE_TEXT = "synthetic-private-text"


@dataclass(frozen=True)
class CompilerLimitCase:
    constraint: str
    stage: str
    code: str
    limit: int
    observed: int | None
    configuration: dict[str, Any]
    over_operations: list[dict[str, Any]]
    at_limit_operations: list[dict[str, Any]]
    # None when the at-limit patch compiles; otherwise the different reviewed
    # constraint that refuses it first (the tested bound itself is not hit).
    at_limit_refusal: str | None = None
    # The at-limit dashboard when the boundary is set by its size.
    at_limit_configuration: dict[str, Any] | None = None

    @property
    def at_limit_config(self) -> dict[str, Any]:
        if self.at_limit_configuration is None:
            return self.configuration
        return self.at_limit_configuration

    def expected_details(self) -> dict[str, Any]:
        details: dict[str, Any] = {
            "reason": self.code,
            "dashboard_error_code": self.code,
            "constraint": self.constraint,
            "stage": self.stage,
            "limit": self.limit,
        }
        if self.observed is not None:
            details["observed"] = self.observed
        return details


def _patch_op(
    operation_id: str, kind: str, path: str, value: Any = ...
) -> dict[str, Any]:
    row: dict[str, Any] = {"operation_id": operation_id, "operation": kind, "path": path}
    if value is not ...:
        row["value"] = value
    return row


def _nested(depth: int) -> Any:
    value: Any = PRIVATE_TEXT
    for _ in range(depth):
        value = [value]
    return value


def _nested_mapping(levels: int) -> dict[str, Any]:
    root: dict[str, Any] = {}
    current = root
    for _ in range(levels):
        current[PRIVATE_KEY] = {}
        current = current[PRIVATE_KEY]
    return root


def _size(value: Any, *, ensure_ascii: bool = False) -> int:
    return len(
        json.dumps(
            value, sort_keys=True, separators=(",", ":"), ensure_ascii=ensure_ascii
        ).encode("utf-8")
    )


def _padded_text(target_bytes: int) -> str:
    """A JSON string whose canonical serialization is exactly target_bytes."""

    return PRIVATE_TEXT + "x" * (target_bytes - 2 - len(PRIVATE_TEXT))


def _patch_bytes_operations(target: int) -> list[dict[str, Any]]:
    operations = [
        _patch_op(f"bytes_{index}", "add", f"/{PRIVATE_KEY}_{index}", "")
        for index in range(3)
    ]
    remaining = target - _size(operations)
    for index, row in enumerate(operations):
        share = remaining // 3 + (1 if index < remaining % 3 else 0)
        row["value"] = (PRIVATE_TEXT + "x" * share)[:share] if share else ""
    assert _size(operations) == target
    return operations


def _patch_node_operations(nodes: int) -> list[dict[str, Any]]:
    # One list node plus, per operation, the row, three strings and a value
    # list whose own node is counted with its items.
    items = nodes - 1 - 3 * 5
    shares = [items // 3 + (1 if index < items % 3 else 0) for index in range(3)]
    return [
        _patch_op(
            f"nodes_{index}", "add", f"/{PRIVATE_KEY}_{index}",
            [PRIVATE_TEXT] + [0] * (share - 1),
        )
        for index, share in enumerate(shares)
    ]


def _result_bytes_base() -> dict[str, Any]:
    # 1,000 bytes under the result cap: the change that crosses it stays under
    # the value, patch and growth bounds.
    return {PRIVATE_KEY: _padded_text(MAX_RESULT_CONFIG_BYTES - 1_000), "value": 0}


def _result_bytes_case(target: int) -> list[dict[str, Any]]:
    base = _result_bytes_base()
    text = PRIVATE_TEXT
    result = dict(base, value=text)
    text += "x" * (target - _size(result, ensure_ascii=True))
    assert _size(dict(base, value=text), ensure_ascii=True) == target
    return [_patch_op("result_bytes", "replace", "/value", text)]


def _growth_operations(growth: int) -> list[dict[str, Any]]:
    base = {PRIVATE_KEY: 0}
    text = "é" * 2_730
    text += "x" * (growth - (_size({PRIVATE_KEY: text}, ensure_ascii=True) - _size(base)))
    assert _size({PRIVATE_KEY: text}, ensure_ascii=True) - _size(base) == growth
    return [_patch_op("growth", "replace", f"/{PRIVATE_KEY}", text)]


def compiler_limit_cases() -> tuple[CompilerLimitCase, ...]:
    invalid = "invalid_dashboard_patch"
    failed = "dashboard_patch_compilation_failed"
    pointer_parent = "/" + "/".join([PRIVATE_KEY] * 31)
    return (
        CompilerLimitCase(
            "operation_count", "validation", invalid, 16, 17, {},
            [_patch_op(f"op_{i}", "add", f"/{PRIVATE_KEY}_{i}", PRIVATE_TEXT) for i in range(17)],
            [_patch_op(f"op_{i}", "add", f"/{PRIVATE_KEY}_{i}", PRIVATE_TEXT) for i in range(16)],
        ),
        CompilerLimitCase(
            "pointer_length", "validation", invalid, 1_024, 1_025, {},
            [_patch_op("long", "add", "/" + PRIVATE_KEY + "x" * (1_024 - len(PRIVATE_KEY)), 0)],
            [_patch_op("long", "add", "/" + PRIVATE_KEY + "x" * (1_023 - len(PRIVATE_KEY)), 0)],
        ),
        CompilerLimitCase(
            "pointer_depth", "validation", invalid, 32, 33, _nested_mapping(32),
            [_patch_op("deep", "add", pointer_parent + f"/{PRIVATE_KEY}/leaf", PRIVATE_TEXT)],
            [_patch_op("deep", "add", pointer_parent + "/leaf", PRIVATE_TEXT)],
        ),
        CompilerLimitCase(
            "value_json_depth", "validation", invalid, 48, None, {},
            [_patch_op("deep_value", "add", f"/{PRIVATE_KEY}", _nested(49))],
            [_patch_op("deep_value", "add", f"/{PRIVATE_KEY}", _nested(48))],
            at_limit_refusal="patch_json_depth",
        ),
        CompilerLimitCase(
            "value_json_nodes", "validation", invalid, 10_000, None, {},
            [_patch_op("wide_value", "add", f"/{PRIVATE_KEY}", [PRIVATE_TEXT] + [0] * 9_999)],
            [_patch_op("wide_value", "add", f"/{PRIVATE_KEY}", [PRIVATE_TEXT] + [0] * 9_998)],
            at_limit_refusal="operation_value_bytes",
        ),
        CompilerLimitCase(
            "operation_value_bytes", "validation", invalid, 8_192, 8_193, {},
            [_patch_op("large_value", "add", f"/{PRIVATE_KEY}", _padded_text(8_193))],
            [_patch_op("large_value", "add", f"/{PRIVATE_KEY}", _padded_text(8_192))],
        ),
        CompilerLimitCase(
            "patch_json_depth", "validation", invalid, 48, None, {},
            [_patch_op("deep_patch", "add", f"/{PRIVATE_KEY}", _nested(47))],
            [_patch_op("deep_patch", "add", f"/{PRIVATE_KEY}", _nested(46))],
        ),
        CompilerLimitCase(
            "patch_json_nodes", "validation", invalid, 10_000, None, {},
            _patch_node_operations(10_001),
            _patch_node_operations(10_000),
            at_limit_refusal="patch_bytes",
        ),
        CompilerLimitCase(
            "patch_bytes", "validation", invalid, 16_384, 16_385, {},
            _patch_bytes_operations(16_385),
            _patch_bytes_operations(16_384),
        ),
        CompilerLimitCase(
            "traversal_nodes", "compilation", failed, 10_000, None,
            {PRIVATE_KEY: [0] * 9_998},
            [_patch_op("broad", "replace", f"/{PRIVATE_KEY}", PRIVATE_TEXT)],
            [_patch_op("broad", "replace", f"/{PRIVATE_KEY}", PRIVATE_TEXT)],
            at_limit_refusal="semantic_leaf_changes",
            at_limit_configuration={PRIVATE_KEY: [0] * 9_997},
        ),
        CompilerLimitCase(
            "result_json_nodes", "compilation", invalid, 10_000, None,
            {PRIVATE_KEY: [0] * 9_998},
            [_patch_op("insert", "add", f"/{PRIVATE_KEY}/0", 0)],
            [_patch_op("insert", "add", f"/{PRIVATE_KEY}/0", 0)],
            at_limit_configuration={PRIVATE_KEY: [0] * 9_997},
        ),
        CompilerLimitCase(
            "result_json_depth", "compilation", invalid, 48, None, _nested_mapping(10),
            [_patch_op("deep_result", "add", "/" + "/".join([PRIVATE_KEY] * 10) + "/leaf", _nested(38))],
            [_patch_op("deep_result", "add", "/" + "/".join([PRIVATE_KEY] * 10) + "/leaf", _nested(37))],
        ),
        CompilerLimitCase(
            "result_config_bytes", "compilation", failed,
            MAX_RESULT_CONFIG_BYTES, MAX_RESULT_CONFIG_BYTES + 1,
            _result_bytes_base(),
            _result_bytes_case(MAX_RESULT_CONFIG_BYTES + 1),
            _result_bytes_case(MAX_RESULT_CONFIG_BYTES),
        ),
        CompilerLimitCase(
            "config_growth_bytes", "compilation", failed, 16_384, 16_385,
            {PRIVATE_KEY: 0},
            _growth_operations(16_385),
            _growth_operations(16_384),
        ),
    )


# HAMCP-641: a governed dashboard provider backed by an in-memory Core store.
# The real ``CoreDashboardProvider`` read code (hashes, envelope measure) runs;
# only the Core body fetch and the one ``lovelace/config/save`` send are fakes.
from types import SimpleNamespace  # noqa: E402

from ha_mcp_engineering.errors import (  # noqa: E402
    DashboardProviderError,
    ErrorCode,
)
from ha_mcp_engineering.providers.core_dashboard import (  # noqa: E402
    CoreDashboardProvider,
    CoreDashboardSaver,
    GovernedDashboardProvider,
)


class FakeCoreError(Exception):
    """A Core command error carrying the ``code`` the real handler sends."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


class FakeCoreDashboards:
    """One storage dashboard held as Core would hold it, counting every call."""

    def __init__(
        self,
        configuration: dict[str, Any],
        *,
        url_path: str = "operations",
        version: str = "2026.12.0",
        mode: str = "storage",
    ) -> None:
        self.configuration = deepcopy(configuration)
        self.url_path = url_path
        self.version = version
        self.mode = mode
        self.read_count = 0
        self.save_count = 0
        self.saved: list[dict[str, Any]] = []
        self.read_error: BaseException | None = None
        self.save_error: BaseException | None = None
        self.save_changes_configuration = True
        self.available = True
        self.on_read: Any = None  # async callable(read_count) run before each read replies
        self.hang_save = False  # the save command never answers (cancellation tests)
        self.core_runtime = SimpleNamespace(
            current_observation=SimpleNamespace(version=version),
            route_status=lambda ids: {"available": self.available},
        )
        outer = self

        class _Native(CoreDashboardProvider):
            async def _body(self, url_path: str) -> dict[str, Any]:
                outer.read_count += 1
                if outer.on_read is not None:
                    await outer.on_read(outer.read_count)
                if outer.read_error is not None:
                    raise outer.read_error
                if url_path != outer.url_path:
                    raise DashboardProviderError(
                        ErrorCode.UPSTREAM_DASHBOARD_NOT_CONFIGURED,
                        details={"failure_category": "dashboard_not_found"},
                    )
                return {
                    "config": deepcopy(outer.configuration),
                    "url_path": outer.url_path,
                    "mode": outer.mode,
                    "row_mode": outer.mode,
                    "dashboard_id": outer.url_path,
                    "redacted": 0,
                    "categories": (),
                    "partial": False,
                    "warnings": [],
                }

        async def _command(payload: dict[str, Any]) -> None:
            outer.save_count += 1
            outer.saved.append(deepcopy(payload))
            if outer.hang_save:
                await asyncio.Event().wait()
            if outer.save_changes_configuration:
                outer.configuration = deepcopy(payload["config"])
            if outer.save_error is not None:
                raise outer.save_error

        self.native = _Native()
        self.saver = CoreDashboardSaver(command=_command)
        self.provider = GovernedDashboardProvider(self.native, self.saver, self.core_runtime)

    SAVE = "lovelace/config/save"

    def names(self) -> list[str]:
        """Every command Core received, in kind order: reads, then saves."""

        return ["lovelace/config"] * self.read_count + [self.SAVE] * self.save_count

    def reject_write(self) -> None:
        """Core answers the save with its ``error`` and keeps the old dashboard."""

        self.save_error = FakeCoreError("error")
        self.save_changes_configuration = False

    def commit_then_lose_reply(self) -> None:
        """The save lands, then the connection dies before the reply."""

        self.save_error = ConnectionResetError("synthetic reply loss")
        self.save_changes_configuration = True

    def commit_then_reject(self) -> None:
        """The save lands, but the reply reports an error."""

        self.save_error = FakeCoreError("error")
        self.save_changes_configuration = True
