#!/usr/bin/env python3
"""Generate change stores that exact shipped v2.4.2-beta.25 code left behind.

HAMCP-882 (2.21.0): the add-on is updated while a change with several steps is
under way. Each store here is written only by the exact v2.4.2-beta.25 plan
service, F3 runtime and stores:

1. a change of three made-up steps is approved and applied, and the process
   dies right before the intent of step 1 (``before_step_1``) or step 2
   (``before_step_2``);
2. v2.4.2-beta.25 starts again, marks the plan as interrupted, and its own
   recovery passes send that step;
3. the result of the step cannot be read yet, and the process ends there.

The whole plan storage is then copied verbatim (without its empty lock files),
with its audit log, so that current code can go on with it. Nothing is
reconstructed or edited.
"""

from __future__ import annotations

import argparse
import asyncio
from datetime import timedelta
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
from typing import Any


SOURCE_TAG = "v2.4.2-beta.25"
SOURCE_COMMIT = "5cbc80f9f23b69f0ef5c030bad16e6878cf4088c"
FIXTURE_DIR = "hamcp882_beta25_running_change"
PROVENANCE_NAME = "hamcp882_beta25_running_change_provenance.json"
KINDS = {"before_step_1": 0, "before_step_2": 1}
HARNESS = "tests.test_hamcp797_restored_plans"
PASS_INTERVAL = timedelta(seconds=60)
MAX_PASSES = 25


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _source_commit(source_root: Path) -> str:
    return subprocess.check_output(
        ["git", "-C", str(source_root), "rev-parse", "HEAD"], text=True
    ).strip()


def _source_changes(source_root: Path) -> str:
    return subprocess.check_output(
        ["git", "-C", str(source_root), "status", "--porcelain"], text=True
    ).strip()


def _parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser()
    parser.add_argument("--source-root", type=Path, required=True)
    parser.add_argument("--output-dir", type=Path, required=True)
    parser.add_argument("--generated-at", required=True)
    return parser.parse_args()


async def _record(harness: Any, step: int, destination: Path) -> dict[str, Any]:
    case = harness._LaterSteps()
    await case.asyncSetUp()
    try:
        created = await case.create_hvac_plan()
        await case.killed(created, after="nothing", step=step)
        if len(case.sent()) != step:
            raise SystemExit("the stop was not right before the step")
        read, write, unreadable = case.gateway.read, case.gateway.write, []

        async def noted_read(*args: Any, **kwargs: Any) -> Any:
            if unreadable:
                raise RuntimeError("synthetic unreachable")
            return await read(*args, **kwargs)

        async def noted_write(*args: Any, **kwargs: Any) -> Any:
            answer = await write(*args, **kwargs)
            unreadable.append(True)
            return answer

        case.gateway.read, case.gateway.write = noted_read, noted_write
        for number in range(MAX_PASSES):
            case.clock[0] += PASS_INTERVAL
            await case.sweep("periodic" if number else "startup")
            if unreadable:
                break
        else:
            raise SystemExit("the shipped recovery did not send the step")
        # One more pass sees that the result still cannot be read.
        case.clock[0] += PASS_INTERVAL
        await case.sweep()
        # The empty transaction lock files are per-process mutexes, not records.
        shutil.copytree(
            case.root / "plans",
            destination / "plans",
            ignore=shutil.ignore_patterns("*.lock"),
        )
        shutil.copyfile(case.audit_path, destination / "audit.jsonl")
        plan, task = case.plan(created), case.task(created)
        child = case.child(created, step)
        return {
            "plan_id": plan.plan_id,
            "plan_hash": created["plan_hash"],
            "task_id": task.task_id,
            "sent_steps": len(case.sent()),
            "last_write_at": case.clock[0].isoformat(),
            "approval_expires_at": plan.approval.approval_expires_at,
            "plan_status": plan.status.value,
            "plan_outcome": plan.execution_outcome,
            "plan_failure_information": plan.failure_information,
            "task_state": task.state.value,
            "steps": [each.execution_status.value for each in plan.operations],
            "step_has_text": [
                bool(each.failure_information) for each in plan.operations
            ],
            "sent_step_outcome": child.normalized_outcome,
        }
    finally:
        await case.asyncTearDown()
        case.doCleanups()


def main() -> int:
    args = _parse_args()
    source_root = args.source_root.resolve()
    output_dir = args.output_dir.resolve()
    if _source_commit(source_root) != SOURCE_COMMIT or _source_changes(source_root):
        raise SystemExit(f"source root is not exact shipped {SOURCE_TAG}")
    target = output_dir / FIXTURE_DIR
    if target.exists():
        raise SystemExit(f"refusing to overwrite {target}")

    os.chdir(source_root)
    sys.path[:0] = [str(source_root), str(source_root / "hass_mcp_engineering_beta")]
    from tests import test_hamcp797_restored_plans as harness  # noqa: PLC0415

    sources = (
        HARNESS,
        "ha_mcp_engineering.application",
        "ha_mcp_engineering.f3.models",
        "ha_mcp_engineering.f3.persistence",
        "ha_mcp_engineering.f3.locks",
        "ha_mcp_engineering.f3.executor",
        "ha_mcp_engineering.f3_runtime.repository",
        "ha_mcp_engineering.f3_runtime.runtime",
        "ha_mcp_engineering.governance.service",
        "ha_mcp_engineering.governance.storage",
    )
    hashes = {}
    for name in sources:
        imported = Path(sys.modules[name].__file__).resolve()
        if not imported.is_relative_to(source_root):
            raise SystemExit(f"{name} was not imported from the source root")
        hashes[str(imported.relative_to(source_root))] = _sha256(imported)

    records = {
        kind: asyncio.run(_record(harness, step, target / kind))
        for kind, step in KINDS.items()
    }
    script = "scripts/generate_hamcp882_beta25_running_change_fixture.py"
    provenance = {
        "schema_version": 1,
        "compatibility_model": "hamcp882-beta25-running-change-v1",
        "generated_at": args.generated_at,
        "generator": script,
        "generator_command": (
            f"python {script} --source-root <exact-{SOURCE_TAG}-clone> "
            f"--output-dir tests/fixtures --generated-at {args.generated_at}"
        ),
        "generator_sha256": _sha256(Path(__file__).resolve()),
        "source": {
            "commit": SOURCE_COMMIT,
            "tag": SOURCE_TAG,
            "writer": (
                f"{HARNESS}._LaterSteps on the exact source revision (plan "
                "creation, approval, apply, a stop, then the shipped start and "
                "recovery passes)"
            ),
            "source_sha256": hashes,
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
            for kind in KINDS
        },
        "boundary": (
            "Hash-bearing bytes are copied verbatim from the exact "
            f"{SOURCE_TAG} writers and must not be edited. The change, its "
            "targets and the read that fails are made up."
        ),
    }
    (output_dir / PROVENANCE_NAME).write_text(
        json.dumps(provenance, indent=2, sort_keys=True) + "\n", encoding="utf-8"
    )
    print(json.dumps(records, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
