#!/usr/bin/env python3
"""Generate exact shipped v2.4.2-beta.23 add-on restart plan records for HAMCP-809.

HAMCP-809 (2.19.0 A2) adds five add-on operation values to the persisted plan
vocabulary (``restart_self_addon``, ``start_addon``, ``stop_addon``,
``update_addon`` and ``set_addon_options``). Every record here is written by
the exact v2.4.2-beta.23 governance service through that revision's own
``tests.test_2_1a_beta2_operational_lifecycle`` harness, on the legacy
``restart_addon`` path:

- ``created_restart_addon``: a proposal with no approval requested;
- ``approved_restart_addon``: externally approved and never applied;
- ``applied_restart_addon``: applied once and verified.

The persisted bytes are copied verbatim; they are never reconstructed or
edited. The shipped plan view of each record is recorded beside it, and the
shipped reader's outcome for each new operation value (a copy of the created
record with only ``operation`` changed, never written to the fixture) is
recorded as ``shipped_reader_new_operations``.
"""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
from typing import Any


SOURCE_TAG = "v2.4.2-beta.23"
SOURCE_COMMIT = "45958a3908d351b4dbba192bfdca3002a3c02483"
FIXTURE_DIR = "hamcp809_beta23_addon_plans"
PROVENANCE_NAME = "hamcp809_beta23_addon_plans_provenance.json"
TARGET = "local_test_addon"
NEW_OPERATIONS = (
    "restart_self_addon",
    "start_addon",
    "stop_addon",
    "update_addon",
    "set_addon_options",
)


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _source_commit(source_root: Path) -> str:
    return subprocess.check_output(
        ["git", "-C", str(source_root), "rev-parse", "HEAD"],
        text=True,
    ).strip()


def _parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser()
    parser.add_argument("--source-root", type=Path, required=True)
    parser.add_argument("--output-dir", type=Path, required=True)
    parser.add_argument("--generated-at", required=True)
    return parser.parse_args()


def _record_path(root: Path, plan_id: str) -> Path:
    found = [
        path for path in (root / "plans").rglob(f"{plan_id}.json") if path.is_file()
    ]
    if len(found) != 1:
        raise SystemExit(f"historical writer stored {len(found)} records for {plan_id}")
    return found[0]


def _shipped_view(case: Any, plan_id: str) -> dict[str, Any]:
    view = case.service.get_plan(plan_id)
    operational = case.repository.get(plan_id).operational
    return {
        "status": view["status"],
        "operation": view["operation"],
        "approval_lifecycle": view["approval_lifecycle"],
        "dispatch_attempt_count": (operational.dispatch or {}).get("attempt_count", 0),
        "verification_status": operational.verification.status
        if operational.verification is not None
        else None,
    }


def _new_operation_outcomes(beta23: Any, record: Path) -> dict[str, str]:
    """The shipped reader's outcome for each new operation value."""

    from ha_mcp_engineering.governance.storage import (  # noqa: PLC0415
        ChangePlanRepository,
        ChangePlanStorageError,
    )

    original = json.loads(record.read_text(encoding="utf-8"))
    outcomes: dict[str, str] = {}
    # The control (operation unchanged) must load from the same placement, so
    # each refusal below is the operation value's and not the placement's.
    for operation in ("restart_addon", *NEW_OPERATIONS):
        with tempfile.TemporaryDirectory() as temp:
            plans = Path(temp) / "plans"
            repository = ChangePlanRepository(plans)
            destination = plans / record.parent.name / record.name
            destination.parent.mkdir(parents=True, exist_ok=True)
            destination.write_text(
                json.dumps({**original, "operation": operation}), encoding="utf-8"
            )
            try:
                loaded = repository.read_for_inspection(original["plan_id"])
            except ChangePlanStorageError as error:
                if operation == "restart_addon":
                    raise SystemExit(f"the control copy did not load: {error}")
                outcomes[operation] = f"refused: {type(error).__name__}: {error}"
            else:
                if (
                    operation != "restart_addon"
                    or loaded is None
                    or loaded.plan_id != original["plan_id"]
                ):
                    raise SystemExit(f"the shipped reader accepted {operation}")
    del beta23
    return outcomes


async def _record(beta23: Any, kind: str, destination: Path) -> dict[str, Any]:
    case = beta23.GovernedOperationalLifecycleTests()
    await case.asyncSetUp()
    try:
        created = await case.create_for("restart_addon", TARGET)
        plan = created["plan"]
        if created["provider_dispatch_occurred"] or case.lifecycle.dispatch_count:
            raise SystemExit("historical writer dispatched at planning")
        if kind in ("approved_restart_addon", "applied_restart_addon"):
            plan = await case.grant(created)
        if kind == "applied_restart_addon":
            result = await case.service.apply(plan["plan_id"], plan["plan_hash"])
            if result["status"] != "applied" or case.lifecycle.dispatch_count != 1:
                raise SystemExit(f"historical writer did not apply once: {result}")
        root = Path(case.temp.name)
        record = _record_path(root, plan["plan_id"])
        view = _shipped_view(case, plan["plan_id"])
        relative = record.relative_to(root)
        (destination / relative.parent).mkdir(parents=True, exist_ok=False)
        shutil.copyfile(record, destination / relative)
        outcomes = (
            _new_operation_outcomes(beta23, record)
            if kind == "created_restart_addon"
            else None
        )
        return {
            "plan_id": plan["plan_id"],
            "plan_hash": plan["plan_hash"],
            "operation": "restart_addon",
            "target": TARGET,
            "clock": case.clock.value.isoformat(),
            "provider_dispatch_count": case.lifecycle.dispatch_count,
            "shipped_view": view,
            **(
                {"shipped_reader_new_operations": outcomes}
                if outcomes is not None
                else {}
            ),
        }
    finally:
        await case.asyncTearDown()
        case.doCleanups()


def main() -> int:
    args = _parse_args()
    source_root = args.source_root.resolve()
    output_dir = args.output_dir.resolve()
    if _source_commit(source_root) != SOURCE_COMMIT:
        raise SystemExit("source root is not exact shipped v2.4.2-beta.23")
    target = output_dir / FIXTURE_DIR
    if target.exists():
        raise SystemExit(f"refusing to overwrite {target}")

    os.chdir(source_root)
    sys.path[:0] = [str(source_root), str(source_root / "hass_mcp_engineering_beta")]
    from tests import test_2_1a_beta2_operational_lifecycle as beta23  # noqa: PLC0415

    for name in (
        "tests.test_2_1a_beta2_operational_lifecycle",
        "ha_mcp_engineering.governance.service",
        "ha_mcp_engineering.governance.storage",
        "ha_mcp_engineering.governance.models",
    ):
        imported = Path(sys.modules[name].__file__).resolve()
        if not imported.is_relative_to(source_root):
            raise SystemExit(f"{name} was not imported from the source root")

    records: dict[str, dict[str, Any]] = {}
    for kind in (
        "created_restart_addon",
        "approved_restart_addon",
        "applied_restart_addon",
    ):
        records[kind] = asyncio.run(_record(beta23, kind, target / kind))

    generator = Path(__file__).resolve()
    governance = source_root / "hass_mcp_engineering_beta/ha_mcp_engineering/governance"
    provenance = {
        "schema_version": 1,
        "compatibility_model": "hamcp809-beta23-addon-plan-vocabulary-v1",
        "generated_at": args.generated_at,
        "generator": "scripts/generate_hamcp809_beta23_addon_plan_fixture.py",
        "generator_command": (
            "python scripts/generate_hamcp809_beta23_addon_plan_fixture.py "
            "--source-root <exact-v2.4.2-beta.23-clone> --output-dir tests/fixtures "
            f"--generated-at {args.generated_at}"
        ),
        "generator_sha256": _sha256(generator),
        "source": {
            "commit": SOURCE_COMMIT,
            "tag": SOURCE_TAG,
            "writer": (
                "tests.test_2_1a_beta2_operational_lifecycle."
                "GovernedOperationalLifecycleTests on the exact source revision "
                "(create_addon_restart_plan, the external approval grant and apply)"
            ),
            "service_source_sha256": _sha256(governance / "service.py"),
            "storage_source_sha256": _sha256(governance / "storage.py"),
            "models_source_sha256": _sha256(governance / "models.py"),
        },
        "records": {
            kind: {
                **records[kind],
                "files": {
                    str(path.relative_to(target / kind)): _sha256(path)
                    for path in sorted((target / kind).rglob("*"))
                    if path.is_file()
                },
            }
            for kind in records
        },
        "boundary": (
            "Hash-bearing bytes are copied verbatim from the exact "
            "v2.4.2-beta.23 writer and must not be edited.  Current code reads "
            "them without rewriting them; shipped_view is the view the shipped "
            "code returned for each record, and shipped_reader_new_operations "
            "is the shipped reader's outcome for a copy of the created record "
            "carrying each HAMCP-809 operation value (never written here)."
        ),
    }
    (output_dir / PROVENANCE_NAME).write_text(
        json.dumps(provenance, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    print(json.dumps(records, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
