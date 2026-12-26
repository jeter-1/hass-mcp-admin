"""Open a store of add-on restart records with exact shipped code (HAMCP-860).

Run as its own process with ``PYTHONPATH`` set to an extracted beta.24 or
beta.25 source tree. It copies the store in, starts the shipped service on it
wired as shipped (no native add-on client), optionally applies the plan, runs
recovery at the requested times and prints what it saw as JSON. Nothing of the
current source is imported.
"""

from __future__ import annotations

import asyncio
from datetime import datetime
import json
from pathlib import Path
import shutil
import sys


async def main(source: Path, store: Path, request: dict) -> dict:
    from tests import test_hamcp809_addon_restart_service as shipped  # noqa: PLC0415
    import ha_mcp_engineering  # noqa: PLC0415

    for module in (shipped, ha_mcp_engineering):
        if not Path(module.__file__).resolve().is_relative_to(source):
            raise SystemExit(f"{module.__name__} is not the shipped one")
    case = shipped._ServiceHarness()
    await case.asyncSetUp()
    try:
        plans = Path(case.temp.name) / "plans"
        shutil.rmtree(plans, ignore_errors=True)
        shutil.copytree(store / "plans", plans)

        def move_to(moment: str) -> None:
            now, then = case.clock(), datetime.fromisoformat(moment)
            case.clock.advance(seconds=(then - now).total_seconds())

        move_to(request["times"][0])
        lifecycle = shipped.gateway(
            None, legacy=case.legacy, process_instance_id="synthetic-rollback"
        )
        service = shipped._with_f3(case, case.service(lifecycle), lifecycle)
        runtime = service.f3_runtime
        await runtime.recover_once("startup")
        answer = {"ready": runtime.readiness_state()["execution_ready"]}
        path = next(plans.rglob(f"{request['plan_id']}.json"), None)
        if path is not None:
            plan = case.repository.get(request["plan_id"])
            answer["status"] = plan.status.value
            answer["operation"] = plan.operation.value
        if request.get("apply"):
            try:
                result = await service.apply(
                    request["plan_id"], request["plan_hash"]
                )
                answer["apply"] = result.get("task_state")
                answer["provider_dispatch_occurred"] = result.get(
                    "provider_dispatch_occurred"
                )
            except Exception as exc:  # noqa: BLE001 - the class is the answer
                answer["apply"] = str(getattr(exc, "code", type(exc).__name__))
        for moment in request["times"][1:]:
            move_to(moment)
            await runtime.recover_once("periodic")
        answer["sends"] = [
            name for name, *_ in case.legacy.calls if name == "restart_addon"
        ]
        answer["rows"] = sorted(
            [row.key, row.conflict_hold] for row in runtime.locks.records()
        )
        if request.get("child_id"):
            record = runtime.children.get(request["child_id"])
            answer["outcome"] = record.normalized_outcome
            answer["dispatch_count"] = record.dispatch_count
        return answer
    finally:
        await case.asyncTearDown()
        case.doCleanups()


if __name__ == "__main__":
    result = asyncio.run(
        main(Path(sys.argv[1]).resolve(), Path(sys.argv[2]), json.loads(sys.argv[3]))
    )
    print("RESULT " + json.dumps(result))
