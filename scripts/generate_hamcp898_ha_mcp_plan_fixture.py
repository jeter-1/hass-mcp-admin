#!/usr/bin/env python3
"""Generate stored plans with ha-mcp as provider, written by exact shipped code.

HAMCP-898 (2.21.0 H3) removes the ha-mcp transport. A store can still hold
plans that an earlier version wrote for it. Every record here is written only
by the exact shipped plan service, F3 runtime, child store and lock store of
one of two versions, on synthetic data:

- ``v2.4.2-beta.19``: the last version whose reload, Home Assistant restart,
  add-on restart, full backup and dashboard save all went through ha-mcp;
- ``v2.4.2-beta.10``: the last version before 2026-11-19.

One run per operation gives four copies of the whole plan storage:

- ``approved``: externally approved, never applied;
- ``unsent``: the disk just before the send is recorded, with the child
  prepared and its locks held, as a process that ended there leaves it;
- ``sent``: the disk when the send is recorded and the provider is called;
- ``done``: the same task ended and verified.

``v2.4.2-beta.10`` also gives ``policy_drift/approved``: an approved rollback
of a created automation. Since v2.4.2-beta.15 the policy evaluator adds a reason
to such a plan, so today's decision differs from the stored one (HAMCP-863). No
plan of the five operations above drifts, so this record is not an ha-mcp plan.

The copies are verbatim, without the empty lock files. Nothing is
reconstructed or edited.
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
from typing import Any


SOURCE_COMMITS = {
    "v2.4.2-beta.10": "6449c7b385bbef0ede399ef3b3a334dfd26fea76",
    "v2.4.2-beta.19": "cb8e6d9f4a542cbdc5f8abf73627b2fe7a3adb0c",
}
FIXTURE_DIR = "hamcp898_ha_mcp_plans"
OPERATIONS = (
    "reload",
    "core_restart",
    "addon_restart",
    "full_backup",
    "dashboard_save",
)
STATES = ("approved", "unsent", "sent", "done")
POLICY_DRIFT = "policy_drift"
POLICY_DRIFT_TAG = "v2.4.2-beta.10"
SOURCES = (
    "tests.test_f3_runtime_integration",
    "tests.test_dashboard_update_mvp",
    "ha_mcp_engineering.f3.models",
    "ha_mcp_engineering.f3.persistence",
    "ha_mcp_engineering.f3.locks",
    "ha_mcp_engineering.f3.executor",
    "ha_mcp_engineering.f3_runtime.repository",
    "ha_mcp_engineering.f3_runtime.runtime",
    "ha_mcp_engineering.governance.service",
    "ha_mcp_engineering.governance.storage",
)


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser()
    parser.add_argument("--source-tag", choices=sorted(SOURCE_COMMITS), required=True)
    parser.add_argument("--source-root", type=Path, required=True)
    parser.add_argument("--output-dir", type=Path, required=True)
    parser.add_argument("--generated-at", required=True)
    return parser.parse_args()


async def _create(case: Any, operation: str) -> dict[str, Any]:
    if operation == "dashboard_save":
        created = await case._plan()
        await case._approve(created)
        return created
    service = case.service
    created = await (
        service.create_reload_plan(reload_target="automation")
        if operation == "reload"
        else service.create_home_assistant_restart_plan()
        if operation == "core_restart"
        else service.create_backup_plan(backup_name="Synthetic full backup")
        if operation == "full_backup"
        else service.create_addon_restart_plan(addon_slug="local_test_addon")
    )
    return await case._grant(created)


async def _record(
    operational: Any, dashboard: Any, operation: str, destination: Path
) -> dict[str, Any]:
    save = operation == "dashboard_save"
    case = (
        dashboard.DashboardUpdateRuntimeTests()
        if save
        else operational.F3BackupActivationTests()
        if operation == "full_backup"
        else operational.F3OperationalActivationTests()
    )
    await case.asyncSetUp()
    try:
        root = case.root if save else Path(case.temp.name)
        children = case.runtime.children
        views: dict[str, dict[str, Any]] = {}

        def copy(state: str) -> None:
            if state in views:
                raise SystemExit(f"{operation}: a second {state} copy")
            # The empty transaction lock files are per-process mutexes.
            shutil.copytree(
                root / "plans",
                destination / state / "plans",
                ignore=shutil.ignore_patterns(".*.lock"),
            )
            views[state] = {
                "locks": [
                    {
                        "key": row.key,
                        "generation": row.generation,
                        "conflict_hold": row.conflict_hold,
                    }
                    for row in case.runtime.locks.records()
                ],
            }

        commit = children.commit_dispatch_intent

        def commit_after_copy(*args: Any, **kwargs: Any) -> Any:
            copy("unsent")
            return commit(*args, **kwargs)

        children.commit_dispatch_intent = commit_after_copy
        if save:
            write = case.dashboard.write

            async def write_after_copy(**arguments: Any) -> Any:
                copy("sent")
                return await write(**arguments)

            case.dashboard.write = write_after_copy
        else:
            name = {
                "reload": "dispatch_reload",
                "core_restart": "dispatch_home_assistant_restart",
                "addon_restart": "dispatch_addon_restart",
                "full_backup": "create_full_backup",
            }[operation]
            sender = case.gateway if operation == "full_backup" else case.lifecycle
            send = getattr(sender, name)

            async def send_with_copy(*args: Any, before_dispatch: Any) -> Any:
                async def recorded() -> None:
                    await before_dispatch()
                    copy("sent")

                return await send(*args, before_dispatch=recorded)

            setattr(sender, name, send_with_copy)

        plan = await _create(case, operation)
        copy("approved")
        result = await case.service.apply(plan["plan_id"], plan["plan_hash"])
        task_id = result["task_id"]
        for _ in range(3):
            if result.get("task_state", result.get("state")) == "succeeded_verified":
                break
            case.clock.advance(seconds=120)
            await case.runtime.recover_once("periodic")
            result = case.service.get_execution_task(task_id)
        if result.get("task_state", result.get("state")) != "succeeded_verified":
            raise SystemExit(f"{operation} did not end verified")
        copy("done")
        if tuple(views) != STATES or views["done"]["locks"]:
            raise SystemExit(f"{operation} has unexpected copies: {views}")
        if not views["unsent"]["locks"] or not views["sent"]["locks"]:
            raise SystemExit(f"{operation} held no lock while it ran")
        stored = case.repository if save else case.service.repository
        (declaration,) = children.declarations_for_task(task_id)
        return {
            "plan_id": plan["plan_id"],
            "plan_hash": plan["plan_hash"],
            "provider": stored.get(plan["plan_id"]).operational.provider,
            "task_id": task_id,
            "child_id": declaration["child_id"],
            "capability_id": declaration["capability_id"],
            "clock": case.service.now().isoformat(),
            "states": views,
        }
    finally:
        await case.asyncTearDown()
        case.doCleanups()


async def _record_policy_drift(created: Any, destination: Path) -> dict[str, Any]:
    from tests.hamcp155_fixtures import automation_config  # noqa: PLC0415

    class Writer(created.CreatedObjectServiceTestCase):
        async def runTest(self) -> None:  # noqa: N802 - unittest name
            """The writer uses only the fixture around it."""

    case = Writer()
    await case.asyncSetUp()
    try:
        forward = await case.applied(
            await case.configuration_plan(
                {
                    "operation_id": "create_1",
                    "resource_type": "automation",
                    "action": "create",
                    "target_id": "porch_light",
                    "proposed_config": automation_config("porch_light"),
                    "depends_on": [],
                }
            )
        )
        _rollback, plan = await case.rollback_plan(forward, approve=True)
        shutil.copytree(
            Path(case.root) / "plans",
            destination / "approved" / "plans",
            ignore=shutil.ignore_patterns(".*.lock"),
        )
        stored = case.service.repository.get(plan["plan_id"])
        return {
            "plan_id": stored.plan_id,
            "plan_hash": plan["plan_hash"],
            "created_plan_id": forward["plan_id"],
            "policy_reason_codes": list(stored.policy_decision.reason_codes),
            "clock": case.service.now().isoformat(),
            "states": {"approved": {"locks": []}},
        }
    finally:
        await case.asyncTearDown()
        case.doCleanups()


def main() -> int:
    args = _parse_args()
    source_root = args.source_root.resolve()
    output_dir = args.output_dir.resolve()
    tag, commit = args.source_tag, SOURCE_COMMITS[args.source_tag]
    head = subprocess.check_output(
        ["git", "-C", str(source_root), "rev-parse", "HEAD"], text=True
    ).strip()
    if head != commit:
        raise SystemExit(f"source root is not exact shipped {tag}")
    short = tag.removeprefix("v2.4.2-").replace(".", "")
    target = output_dir / FIXTURE_DIR / short
    if target.exists():
        raise SystemExit(f"refusing to overwrite {target}")

    os.chdir(source_root)
    sys.path[:0] = [str(source_root), str(source_root / "hass_mcp_engineering_beta")]
    from tests import test_dashboard_update_mvp as dashboard  # noqa: PLC0415
    from tests import test_f3_runtime_integration as operational  # noqa: PLC0415

    hashes = {}
    for name in SOURCES:
        imported = Path(sys.modules[name].__file__).resolve()
        if not imported.is_relative_to(source_root):
            raise SystemExit(f"{name} was not imported from the source root")
        hashes[str(imported.relative_to(source_root))] = _sha256(imported)

    records = {
        operation: asyncio.run(
            _record(operational, dashboard, operation, target / operation)
        )
        for operation in OPERATIONS
    }
    if tag == POLICY_DRIFT_TAG:
        from tests import hamcp329_298_fixtures as created  # noqa: PLC0415

        imported = Path(created.__file__).resolve()
        if not imported.is_relative_to(source_root):
            raise SystemExit("the created-object fixture is not from the source root")
        hashes[str(imported.relative_to(source_root))] = _sha256(imported)
        records[POLICY_DRIFT] = asyncio.run(
            _record_policy_drift(created, target / POLICY_DRIFT)
        )
    script = "scripts/generate_hamcp898_ha_mcp_plan_fixture.py"
    provenance = {
        "schema_version": 1,
        "compatibility_model": "hamcp898-stored-ha-mcp-plans-v1",
        "generated_at": args.generated_at,
        "generator": script,
        "generator_command": (
            f"python {script} --source-tag {tag} --source-root <exact-{tag}-clone> "
            f"--output-dir tests/fixtures --generated-at {args.generated_at}"
        ),
        "generator_sha256": _sha256(Path(__file__).resolve()),
        "source": {
            "commit": commit,
            "tag": tag,
            "writer": (
                "the shipped F3 and dashboard test fixtures on the exact source "
                "revision (plan creation, approval, apply, recovery passes)"
            ),
            "source_sha256": hashes,
        },
        "records": {
            operation: {
                **records[operation],
                "files": {
                    str(path.relative_to(target / operation)): _sha256(path)
                    for path in sorted((target / operation).rglob("*"))
                    if path.is_file()
                },
            }
            for operation in records
        },
        "boundary": (
            "Hash-bearing bytes are copied verbatim from the exact "
            f"{tag} writers and must not be edited."
        ),
    }
    (target / "provenance.json").write_text(
        json.dumps(provenance, indent=2, sort_keys=True) + "\n", encoding="utf-8"
    )
    print(json.dumps(records, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
