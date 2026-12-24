"""Open a plan store with the exact shipped v2.4.2-beta.24 code (HAMCP-797, A24).

Run as its own process with ``PYTHONPATH`` set to an extracted beta.24 source
tree. It copies the store in, starts the shipped runtime on it, runs sweeps at
the requested times, copies the store back and prints what it saw as JSON.
Nothing of the current source is imported.
"""

from __future__ import annotations

import asyncio
from datetime import datetime
import json
from pathlib import Path
import shutil
import sys


async def main(source: Path, store: Path, request: dict) -> dict:
    from tests import test_f3_runtime_integration as shipped  # noqa: PLC0415
    import ha_mcp_engineering  # noqa: PLC0415

    for module in (shipped, ha_mcp_engineering):
        if not Path(module.__file__).resolve().is_relative_to(source):
            raise SystemExit(f"{module.__name__} is not the shipped one")
    case = shipped.F3OperationalActivationTests()
    await case.asyncSetUp()
    try:
        root = Path(case.temp.name)
        shutil.rmtree(root / "plans")
        shutil.copytree(store / "plans", root / "plans")
        shutil.copyfile(store / "audit.jsonl", root / "audit.jsonl")
        case.lifecycle.mode = "ambiguous"

        def move_to(moment: str) -> None:
            now, then = case.clock(), datetime.fromisoformat(moment)
            case.clock.advance(seconds=(then - now).total_seconds())

        move_to(request["times"][0])
        case.runtime = shipped.F3RuntimeIntegration(
            service=case.service,
            storage_root=str(root / "plans"),
            configuration_gateway=shipped._UnusedExactConfigurationGateway(),
            backup_gateway=None,
            lifecycle_gateway=case.lifecycle,
            provider_identity_reader=shipped._provider_identity,
            retention_days=90,
        )
        case.service.f3_runtime = case.runtime
        await case.runtime.recover_once("startup")
        for moment in request["times"][1:]:
            move_to(moment)
            await case.runtime.recover_once("periodic")
        sends, reload_state = case.lifecycle.dispatch_count, None
        if request.get("reload_again"):
            case.lifecycle.mode = "success"
            plan = await case._grant(
                await case.service.create_reload_plan(reload_target="automation")
            )
            result = await case.service.apply(plan["plan_id"], plan["plan_hash"])
            reload_state = result["task_state"]
        child_id = request["child_id"]
        record = case.runtime.children.get(child_id)
        state = case.runtime.children.runtime(child_id)
        answer = {
            "ready": case.runtime.readiness_state()["execution_ready"],
            "rows": [
                [row.key, row.conflict_hold] for row in case.runtime.locks.records()
            ],
            "sends": sends,
            "reload_state": reload_state,
            "outcome": record.normalized_outcome,
            "undelivered": len(record.events) - state["audited_event_count"],
            "authority": state["hold_release_authority"] is not None,
            "hold_tokens": len(state["selective_hold_tokens"]),
            "ended_at": case.clock().isoformat(),
        }
        shutil.rmtree(store / "plans")
        shutil.copytree(root / "plans", store / "plans")
        shutil.copyfile(root / "audit.jsonl", store / "audit.jsonl")
        return answer
    finally:
        await case.asyncTearDown()
        case.doCleanups()


if __name__ == "__main__":
    result = asyncio.run(
        main(Path(sys.argv[1]).resolve(), Path(sys.argv[2]), json.loads(sys.argv[3]))
    )
    print("RESULT " + json.dumps(result))
