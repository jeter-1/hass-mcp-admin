#!/usr/bin/env python3
"""Generate change stores that v2.4.2-beta.25 left at one exact file write.

HAMCP-883, HAMCP-911 (2.21.0): the add-on is updated while v2.4.2-beta.25
finishes a change with several steps. Each store here is written only by the
exact v2.4.2-beta.25 plan service, F3 runtime and stores:

1. a change of three made-up steps is approved and applied, and the process
   dies right before the intent of one step;
2. v2.4.2-beta.25 starts again, marks the plan and its waiting steps as
   interrupted, and its own recovery passes go on with the change;
3. right after the file write named below, the whole plan storage is copied.

``first_step_verified``: the first step is verified, and the plan still says
that it failed. ``task_ended``: every step is verified and the task has ended,
and the plan does not say so yet. ``task_ended_after_outage``: the same, after
the result of the last step could not be read for a while.

The copy is verbatim (without the empty lock files), with the audit log.
Nothing is reconstructed or edited.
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
FIXTURE_DIR = "hamcp883_beta25_stop_points"
PROVENANCE_NAME = "hamcp883_beta25_stop_points_provenance.json"
HARNESS = "tests.test_hamcp797_restored_plans"
PASS_INTERVAL = timedelta(seconds=60)
MAX_PASSES = 25
STEPS = 3
# How many passes cannot read, once the last step was sent.
OUTAGE_PASSES = 1

VERIFIED, FAILED = "applied_verified", "failed"
NOT_ATTEMPTED = "not_attempted_dependency_failure"
# The step before which the process died, whether the reads fail for a while,
# and what the files say right after the write: the status and outcome of the
# plan, the state of the task, the steps of the plan, and the sent steps.
KINDS: dict[str, tuple[int, bool, tuple[Any, ...]]] = {
    "first_step_verified": (
        0,
        False,
        (
            "failed",
            "not_applied",
            "dispatching",
            [VERIFIED, NOT_ATTEMPTED, NOT_ATTEMPTED],
            1,
        ),
    ),
    "task_ended": (
        1,
        False,
        (
            "verification_required",
            "observing",
            "succeeded_verified",
            [VERIFIED, VERIFIED, NOT_ATTEMPTED],
            3,
        ),
    ),
    "task_ended_after_outage": (
        1,
        True,
        (
            "verification_required",
            "observing",
            "succeeded_verified",
            [VERIFIED, VERIFIED, FAILED],
            3,
        ),
    ),
}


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


def _with_an_outage(case: Any) -> list[int]:
    """The reads fail from the send of the last step until the list is empty."""

    read, write, left = case.gateway.read, case.gateway.write, []

    async def failing_read(*args: Any, **kwargs: Any) -> Any:
        if left:
            raise RuntimeError("synthetic unreachable")
        return await read(*args, **kwargs)

    async def noted_write(*args: Any, **kwargs: Any) -> Any:
        answer = await write(*args, **kwargs)
        if len(case.sent()) == STEPS:
            left.extend(range(OUTAGE_PASSES + 1))
        return answer

    case.gateway.read, case.gateway.write = failing_read, noted_write
    return left


async def _record(
    harness: Any,
    step: int,
    outage: bool,
    wanted: tuple[Any, ...],
    destination: Path,
) -> dict[str, Any]:
    case = harness._LaterSteps()
    await case.asyncSetUp()
    replace = os.replace
    try:
        created = await case.create_hvac_plan()
        await case.killed(created, after="nothing", step=step)
        if len(case.sent()) != step:
            raise SystemExit("the stop was not right before the step")
        left = _with_an_outage(case) if outage else []
        found: list[dict[str, Any]] = []

        def copy_the_wanted_moment(source: Any, target: Any, **kwargs: Any) -> None:
            replace(source, target, **kwargs)
            if found or not str(target).startswith(str(case.root / "plans")):
                return
            plan, task = case.plan(created), case.task(created)
            steps = [each.execution_status.value for each in plan.operations]
            if wanted != (
                plan.status.value,
                plan.execution_outcome,
                task.state.value,
                steps,
                len(case.sent()),
            ):
                return
            # The empty transaction lock files are per-process mutexes, and a
            # ".tmp" file was not in place yet: neither is a record.
            shutil.copytree(
                case.root / "plans",
                destination / "plans",
                ignore=shutil.ignore_patterns("*.lock", "*.tmp"),
            )
            shutil.copyfile(case.audit_path, destination / "audit.jsonl")
            children = case.runtime.children
            found.append(
                {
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
                    "steps": steps,
                    "step_receipts": [
                        each.execution_receipt for each in plan.operations
                    ],
                    "step_has_text": [
                        bool(each.failure_information) for each in plan.operations
                    ],
                    "step_record_outcomes": [
                        record.normalized_outcome if record else None
                        for record in (
                            children.get(declaration["child_id"])
                            for declaration in children.declarations_for_task(
                                task.task_id
                            )
                        )
                    ],
                }
            )

        os.replace = copy_the_wanted_moment
        for number in range(MAX_PASSES):
            case.clock[0] += PASS_INTERVAL
            await case.sweep("periodic" if number else "startup")
            if found:
                return found[0]
            if left:
                left.pop()
        raise SystemExit("the shipped recovery never wrote these files")
    finally:
        os.replace = replace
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
        kind: asyncio.run(_record(harness, *how, target / kind))
        for kind, how in KINDS.items()
    }
    script = "scripts/generate_hamcp883_beta25_stop_points_fixture.py"
    provenance = {
        "schema_version": 1,
        "compatibility_model": "hamcp883-beta25-stop-points-v1",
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
                "recovery passes, copied right after one file write)"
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
