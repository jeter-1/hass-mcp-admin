#!/usr/bin/env python3
"""Generate finished children with locks, written by exact v2.4.2-beta.24 code.

HAMCP-797 (2.20.0 R3) ends the lock of five named operations 24 hours after
the send, also for holds that an installed beta.24 already stored. Every
record here is written only by the exact v2.4.2-beta.24 plan service, F3
runtime, child store and lock store:

- ``reload_hold``: a sent reload in manual review with its real hold;
- ``reload_unpromoted``: the same, but making the hold failed (an injected
  lock store error), so the finished child still owns its ordinary lock;
- ``undo_hold``: a sent undo in manual review with its real hold. It must
  never end by time.

The whole plan storage of each case is copied verbatim (without its empty lock
files), with its audit log. Nothing is reconstructed or edited.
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
from unittest.mock import patch


SOURCE_TAG = "v2.4.2-beta.24"
SOURCE_COMMIT = "713e6c03259868ab58eb477728c16462e6c64984"
FIXTURE_DIR = "hamcp797_beta24_holds"
PROVENANCE_NAME = "hamcp797_beta24_holds_provenance.json"
KINDS = ("reload_hold", "reload_unpromoted", "undo_hold")
SOURCES = (
    "tests.test_f3_runtime_integration",
    "tests.test_hamcp271_stranded_children",
    "ha_mcp_engineering.f3.models",
    "ha_mcp_engineering.f3.persistence",
    "ha_mcp_engineering.f3.locks",
    "ha_mcp_engineering.f3.executor",
    "ha_mcp_engineering.f3_runtime.repository",
    "ha_mcp_engineering.f3_runtime.runtime",
    "ha_mcp_engineering.governance.service",
    "ha_mcp_engineering.governance.storage",
)
# Past the evidence deadline of the send, long before 24 hours.
TO_THE_DEADLINE = timedelta(seconds=1900)
SWEEP = timedelta(seconds=30)
SWEEPS = 3


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _source_commit(source_root: Path) -> str:
    return subprocess.check_output(
        ["git", "-C", str(source_root), "rev-parse", "HEAD"], text=True
    ).strip()


def _parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser()
    parser.add_argument("--source-root", type=Path, required=True)
    parser.add_argument("--output-dir", type=Path, required=True)
    parser.add_argument("--generated-at", required=True)
    return parser.parse_args()


async def _sent_reload(case: Any) -> str:
    case.lifecycle.mode = "ambiguous"
    plan = await case._grant(
        await case.service.create_reload_plan(reload_target="automation")
    )
    result = await case.service.apply(plan["plan_id"], plan["plan_hash"])
    return result["task_id"]


async def _sent_undo(case: Any) -> str:
    created = await case.create_automation_plan()
    await case.approve(created)
    await case.service.apply(created["plan_id"], created["plan_hash"])
    undo = await case.service.rollback_change(
        created["plan_id"], created["plan_hash"]
    )
    plan = case.service._load(undo["rollback_plan_id"])
    undo = {"plan_id": plan.plan_id, "plan_hash": case.service.plan_hash(plan)}
    await case.approve(undo)

    def writes() -> int:
        return sum(call[0] == "write" for call in case.gateway.calls)

    forward, read = writes(), case.gateway.read

    async def read_until_the_undo(*target: Any) -> Any:
        if writes() > forward:
            raise RuntimeError("synthetic readback unavailable")
        return await read(*target)

    case.gateway.read = read_until_the_undo
    result = await case.service.apply(undo["plan_id"], undo["plan_hash"])
    return result["task_id"]


async def _record(
    operational: Any, stranded: Any, lock_error: Any, kind: str, destination: Path
) -> dict[str, Any]:
    undo = kind == "undo_hold"
    case = (
        stranded._StrandedFamilyHarness()
        if undo
        else operational.F3OperationalActivationTests()
    )
    await case.asyncSetUp()
    try:
        root = case.root if undo else Path(case.temp.name)

        def advance(step: timedelta) -> None:
            if undo:
                case.clock[0] += step
            else:
                case.clock.advance(seconds=step.total_seconds())

        task_id = await (_sent_undo(case) if undo else _sent_reload(case))
        (declaration,) = case.runtime.children.declarations_for_task(task_id)
        child_id = declaration["child_id"]
        if case.runtime.children.get(child_id).terminal:
            raise SystemExit("the sent child was already finished")
        advance(TO_THE_DEADLINE)
        if kind == "reload_unpromoted":
            with patch.object(
                case.runtime.locks,
                "promote_to_conflict_hold",
                side_effect=lock_error("synthetic"),
            ):
                await case.runtime.recover_once("periodic")
        for _ in range(SWEEPS):
            advance(SWEEP)
            await case.runtime.recover_once("periodic")
        record = case.runtime.children.get(child_id)
        if record.normalized_outcome != "manual_review_required":
            raise SystemExit(f"{kind} did not reach manual review")
        rows = [
            {
                "key": row.key,
                "generation": row.generation,
                "conflict_hold": row.conflict_hold,
            }
            for row in case.runtime.locks.records()
        ]
        if {row["conflict_hold"] for row in rows} != {kind != "reload_unpromoted"}:
            raise SystemExit(f"{kind} has unexpected locks: {rows}")
        runtime = case.runtime.children.runtime(child_id)
        # The empty transaction lock files are per-process mutexes, not records.
        shutil.copytree(
            root / "plans",
            destination / "plans",
            ignore=shutil.ignore_patterns(".*.lock"),
        )
        shutil.copyfile(root / "audit.jsonl", destination / "audit.jsonl")
        return {
            "child_id": child_id,
            "task_id": task_id,
            "plan_id": declaration["plan_id"],
            "capability_id": declaration["capability_id"],
            "committed_at": record.dispatch_intent["committed_at"],
            "dispatch_count": record.dispatch_count,
            "normalized_outcome": record.normalized_outcome,
            "parent_state": str(
                getattr(
                    case.service.task_repository.get(task_id).state,
                    "value",
                    case.service.task_repository.get(task_id).state,
                )
            ),
            "hold_tokens": len(runtime["selective_hold_tokens"]),
            "locks": rows,
            "last_write_at": case.service.now().isoformat(),
        }
    finally:
        await case.asyncTearDown()
        case.doCleanups()


def main() -> int:
    args = _parse_args()
    source_root = args.source_root.resolve()
    output_dir = args.output_dir.resolve()
    if _source_commit(source_root) != SOURCE_COMMIT:
        raise SystemExit(f"source root is not exact shipped {SOURCE_TAG}")
    target = output_dir / FIXTURE_DIR
    if target.exists():
        raise SystemExit(f"refusing to overwrite {target}")

    os.chdir(source_root)
    sys.path[:0] = [str(source_root), str(source_root / "hass_mcp_engineering_beta")]
    from tests import test_f3_runtime_integration as operational  # noqa: PLC0415
    from tests import test_hamcp271_stranded_children as stranded  # noqa: PLC0415
    from ha_mcp_engineering.f3.locks import DurableLockError  # noqa: PLC0415

    hashes = {}
    for name in SOURCES:
        imported = Path(sys.modules[name].__file__).resolve()
        if not imported.is_relative_to(source_root):
            raise SystemExit(f"{name} was not imported from the source root")
        hashes[str(imported.relative_to(source_root))] = _sha256(imported)

    records = {
        kind: asyncio.run(
            _record(operational, stranded, DurableLockError, kind, target / kind)
        )
        for kind in KINDS
    }
    script = "scripts/generate_hamcp797_beta24_hold_fixture.py"
    provenance = {
        "schema_version": 1,
        "compatibility_model": "hamcp797-beta24-finished-child-locks-v1",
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
                "the shipped F3 test fixtures on the exact source revision "
                "(plan creation, approval, apply, then recovery passes)"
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
            f"{SOURCE_TAG} writers and must not be edited."
        ),
    }
    (output_dir / PROVENANCE_NAME).write_text(
        json.dumps(provenance, indent=2, sort_keys=True) + "\n", encoding="utf-8"
    )
    print(json.dumps(records, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
