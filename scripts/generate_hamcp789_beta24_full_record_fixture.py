#!/usr/bin/env python3
"""Generate exact shipped v2.4.2-beta.24 F3 child records at the event bound.

HAMCP-789 (2.20.0 R1) settles a child record that already holds 128 events.
Installed systems can hold such records, written by a shipped version that had
no way to settle them. Every record here is created and grown only by the
exact v2.4.2-beta.24 plan service, F3 runtime, child store and lock store:

- ``pre_intent_full``: a child that never committed a dispatch intent, grown
  by the claim, lock, preflight and pre-intent retry cycle;
- ``post_intent_full``: a child stopped right after its dispatch intent was
  stored, grown by recovery passes that found no usable lock lease (claim,
  then yield, with F3's shipped setting of no recovery containment).

The whole plan storage of each case is copied verbatim (without its empty lock
files), with its audit log, so that current code can reopen it. Nothing is reconstructed or edited. The
shipped code's own refusal to add one more event is recorded for each record.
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


SOURCE_TAG = "v2.4.2-beta.24"
SOURCE_COMMIT = "713e6c03259868ab58eb477728c16462e6c64984"
FIXTURE_DIR = "hamcp789_beta24_full_records"
PROVENANCE_NAME = "hamcp789_beta24_full_records_provenance.json"
KINDS = ("pre_intent_full", "post_intent_full")
HARNESS = "tests.test_f3_orphan_child_recovery"
# Later than any claim or lock lease the shipped timing grants.
PASS_INTERVAL = timedelta(seconds=125)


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


class _Writer:
    """Drive one child through the shipped stores at an advancing time."""

    def __init__(self, harness: Any, case: Any, declaration: dict[str, Any]):
        self.h = harness
        self.children = case.runtime.children
        self.locks = case.runtime.locks
        self.declaration = declaration
        self.child_id = declaration["child_id"]
        self.now = case.service.now()
        self.passes = 0
        self.generation = 0
        self.handle: Any = None

    def claim(self) -> None:
        self.passes += 1
        self.now += PASS_INTERVAL
        self.identity = self.h.ExecutionIdentity(
            task_id=self.child_id,
            plan_id=self.declaration["plan_id"],
            attempt_id=self.declaration["attempt_id"],
            request_id=self.declaration["request_id"],
            owner_id=f"runtime-{self.passes:032x}",
        )
        self.generation = self.children.claim(
            identity=self.identity,
            prepared=self.h._PreparedStub(self.declaration),
            timing=self.h.ExecutorTiming(120, 60, 3, 3),
            now=self.now,
        ).claim_generation

    def _fence(self) -> dict[str, Any]:
        return {
            "owner_id": self.identity.owner_id,
            "claim_generation": self.generation,
            "now": self.now,
        }

    def lock(self) -> None:
        record = self.children.get(self.child_id)
        self.handle = self.locks.acquire_once(
            (
                self.h.LockRequest(
                    key=self.declaration["selective_hold_keys"][0],
                    scopes=(self.h.LockScope.RESOURCE,),
                    mode=self.h.LockMode.EXCLUSIVE,
                    reason_codes=("full_record_fixture",),
                ),
            ),
            owner=self.h.LockOwner(
                owner_id=self.identity.owner_id,
                task_id=self.child_id,
                plan_id=self.declaration["plan_id"],
                operation_id=record.operation,
                attempt_id=self.declaration["attempt_id"],
            ),
            timing=self.h.LockTiming(120, 20, 0, 0.05),
            now=self.now,
        )
        self.children.record_locks(
            self.child_id, handle=self.handle, **self._fence()
        )

    def preflight(self) -> None:
        self.children.record_preflight(self.child_id, **self._fence())

    def retry(self) -> None:
        self.children.record_pre_intent_retry(
            self.child_id,
            diagnostic_code="approval_consumption_failed",
            **self._fence(),
        )
        # The shipped executor releases after it records the retry.
        self.locks.release(self.handle)

    def yield_claim(self) -> None:
        self.children.yield_claim(self.child_id, **self._fence())

    def fill(self, cycle: tuple[Any, ...], bound: int) -> None:
        record = self.children.get(self.child_id)
        length = 0 if record is None else len(record.events)
        step = 0
        while length < bound:
            cycle[step % len(cycle)]()
            step += 1
            record = self.children.get(self.child_id)
            if len(record.events) != length + 1 or record.terminal:
                raise SystemExit("historical writer did not add exactly one event")
            length += 1

    def refusal(self) -> str:
        """The shipped outcome of the next recovery claim on the full record."""

        path = self.children._path(self.child_id)
        before = path.read_bytes()
        try:
            self.claim()
        except Exception as exc:  # noqa: BLE001 - the class is the evidence
            if path.read_bytes() != before:
                raise SystemExit("the refused claim changed the record") from exc
            return type(exc).__name__
        raise SystemExit("historical writer accepted an event past the bound")


async def _record(harness: Any, bound: int, kind: str, destination: Path):
    case = harness.OrphanChildRecoveryTests()
    await case.asyncSetUp()
    try:
        if kind == "pre_intent_full":
            _task, declaration = await case._preintent_active_child(
                "full_pre_intent"
            )
            writer = _Writer(harness, case, declaration)
            cycle = (writer.claim, writer.lock, writer.preflight, writer.retry)
        else:
            _task, declaration = await case._post_intent_active_child(
                "full_post_intent"
            )
            writer = _Writer(harness, case, declaration)
            cycle = (writer.claim, writer.yield_claim)
        writer.fill(cycle, bound)
        last_write = writer.now
        # The empty transaction lock files are per-process mutexes, not records.
        shutil.copytree(
            case.root / "plans",
            destination / "plans",
            ignore=shutil.ignore_patterns(".*.lock"),
        )
        shutil.copyfile(case.audit_path, destination / "audit.jsonl")
        record = writer.children.get(writer.child_id)
        return {
            "child_id": writer.child_id,
            "task_id": declaration["public_task_id"],
            "plan_id": declaration["plan_id"],
            "events": len(record.events),
            "state": record.state,
            "task_state": record.task_state,
            "terminal": record.terminal,
            "dispatch_count": record.dispatch_count,
            "dispatch_intent": record.dispatch_intent is not None,
            "claim_generation": record.claim_generation,
            "event_types": sorted({e["event_type"] for e in record.events}),
            "locks_held": sum(
                lock.task_id == writer.child_id for lock in writer.locks.records()
            ),
            "last_write_at": last_write.isoformat(),
            "shipped_next_claim": writer.refusal(),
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
    from tests import test_f3_orphan_child_recovery as harness  # noqa: PLC0415
    from ha_mcp_engineering.f3.models import MAX_EXECUTION_EVENTS  # noqa: PLC0415

    sources = (
        "tests.test_f3_orphan_child_recovery",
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
        kind: asyncio.run(
            _record(harness, MAX_EXECUTION_EVENTS, kind, target / kind)
        )
        for kind in KINDS
    }
    script = "scripts/generate_hamcp789_beta24_full_record_fixture.py"
    provenance = {
        "schema_version": 1,
        "compatibility_model": "hamcp789-beta24-full-execution-record-v1",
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
                f"{HARNESS}.OrphanChildRecoveryTests on the exact source "
                "revision (plan creation, approval, apply, then the shipped "
                "child and lock stores)"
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
            f"{SOURCE_TAG} writers and must not be edited. shipped_next_claim "
            "is the exception the shipped store raised for one more claim; "
            "that claim ran after the copy and is not part of it."
        ),
    }
    (output_dir / PROVENANCE_NAME).write_text(
        json.dumps(provenance, indent=2, sort_keys=True) + "\n", encoding="utf-8"
    )
    print(json.dumps(records, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
