"""Write ``tests/fixtures/hamcp779_stored_plans.json``: stores of governed
plans as release beta.25 left them on disk.

    python tests/generate_hamcp779_stored_plans.py

Most plans hold one of the texts that only the finder of HAMCP-779 knows; the
others have an identifier shaped like a token, or failed when they were made.
The exact tree of the release is taken from Git into a temporary directory and
its own code and test harness write the stores, in a process of their own;
no value is changed afterwards. Plan ids and approval codes are random, so a
second run gives other bytes of the same shape. The test module holds the
sha256 of the file. Every value is made up.
"""

from __future__ import annotations

import asyncio
import hashlib
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tarfile
import tempfile

ROOT = Path(__file__).resolve().parents[1]
COMMIT = "a1ccce95"
FIXTURE = ROOT / "tests/fixtures/hamcp779_stored_plans.json"
# One find of each family, where a case for all of them would only repeat it.
UNDONE = ("wrapped", "github", "generated_path")
# Identifiers of held steps. "Late" is no secret yet when the release runs.
HELD = {
    "github": "ghp_" + "Ab3dEf6h" * 3,
    "sk": "sk-" + "Ab3Cd4Ef5Gh6Jk7Lm8Np9",
    "late": "Made9-Up-Target-Name",
    "plain": "ordinary_target",
}
OPEN_ID = "ghp_" + "Cd4eF5g6" * 3


def files(root: Path) -> dict[str, str]:
    """Every file of the plan store that is not an empty lock file."""

    return {
        path.relative_to(root).as_posix(): path.read_text(encoding="utf-8")
        for path in sorted(root.rglob("*")) if path.is_file() and path.stat().st_size
    }


def automation(target: str, text: str, action: dict | None = None) -> dict:
    return {
        "id": target, "alias": "Made-up " + target.replace("_", " "), "description": text,
        "mode": "single", "triggers": [], "conditions": [], "actions": [action or {"delay": 1}],
    }


def operation(
    target: str, text: str, operation_id: str = "update_one", action: dict | None = None
) -> dict:
    return {
        "operation_id": operation_id, "resource_type": "automation", "action": "update",
        "target_id": target, "depends_on": [],
        "proposed_config": automation(target, text, action),
    }


def made(reply: dict) -> dict:
    return {"plan_id": reply["plan_id"], "plan_hash": reply["plan_hash"]}


async def configuration_case(known: tuple[str, ...]):
    """The release's configuration harness with the F3 runtime, and its clock."""

    from ha_mcp_engineering.f3_runtime.runtime import F3RuntimeIntegration
    from tests import test_dev14_configuration_plans as dev14
    from tests import test_f3_runtime_integration as f3

    class Case(dev14.ConfigurationPlanTestCase):
        def runTest(self):
            """Only its set-up is used."""

    case = Case()
    await case.asyncSetUp()
    case.moment = case.service.now()
    case.service.now = lambda: case.moment
    case.service.sensitive_values = known
    case.service.f3_runtime = F3RuntimeIntegration(
        service=case.service, storage_root=str(case.root / "plans"),
        configuration_gateway=f3._ExactFakeConfigurationGateway(case.gateway),
        backup_gateway=None, lifecycle_gateway=None,
        provider_identity_reader=f3._provider_identity, retention_days=90,
    )
    await case.service.f3_runtime.recover_once("startup")
    case.gateway.configs.clear()
    return case


def stored(case, plans: dict[str, dict]) -> dict:
    return {
        "now": case.moment.isoformat(), "plans": plans, "files": files(case.root / "plans"),
        "house": [[*key, body] for key, body in case.gateway.configs.items()],
    }


async def configuration(finds: dict[str, str], known: tuple[str, ...]) -> dict:
    """Automation plans: open, ended, ended with an undo beside it, and plans
    that call a script."""

    case = await configuration_case(known)
    try:

        async def plan(target, before, *operations, title="Made-up title"):
            case.gateway.configs[("automation", target)] = automation(target, before)
            return made(await case.service.create_configuration_plan(
                title=title, description="Made-up change", operations=list(operations),
            ))

        async def applied(target, before, text):
            created = await plan(target, before, operation(target, text))
            await case.approve(created)
            done = await case.service.apply(created["plan_id"], created["plan_hash"])
            if done["task_state"] != "succeeded_verified":
                raise SystemExit(f"{target}: {done['task_state']}")
            return created

        plans: dict[str, dict] = {}
        for name, text in finds.items():
            target = "open_" + name
            plans[target] = await plan(
                target, "before", operation(target, "calls " + text), title="Title " + text,
            )
            target = "ended_" + name
            plans[target] = await applied(target, "before " + text, "after")
        for name in UNDONE:
            target = "undone_" + name
            plans[target] = await applied(target, "before " + finds[name], "after")
            undo = await case.service.rollback_change(
                plans[target]["plan_id"], plans[target]["plan_hash"]
            )
            plans["undo_" + name] = {
                "plan_id": undo["rollback_plan_id"], "plan_hash": undo["plan_hash"],
            }
            script = "said_" + name
            case.gateway.configs[("script", script)] = {
                "alias": "Made-up script", "description": "says " + finds[name],
                "mode": "single", "sequence": [{"delay": 1}], "id": script,
            }
            target = "caller_" + name
            plans[target] = await plan(
                target, "before",
                operation(target, "after", action={"action": "script." + script}),
            )
        return stored(case, plans)
    finally:
        await case.asyncTearDown()


async def checked(finds: dict[str, str], known: tuple[str, ...]) -> dict:
    """Plans applied without the F3 runtime whose configuration check failed:
    only this way keeps the answer of the check in the plan."""

    from ha_mcp_engineering.errors import GovernanceError

    case = await configuration_case(known)
    case.service.f3_runtime = None
    try:
        plans = {}
        for name in UNDONE:
            target = "checked_" + name
            case.gateway.configs[("automation", target)] = automation(target, "before")
            plans[name] = made(await case.service.create_configuration_plan(
                title="Made-up title", description="Made-up change",
                operations=[operation(target, "after")],
            ))
            await case.approve(plans[name])
            case.gateway.validation_result = {
                "result": "invalid", "errors": ["Invalid config for made up: " + finds[name]],
            }
            try:
                await case.service.apply(plans[name]["plan_id"], plans[name]["plan_hash"])
            except GovernanceError:
                pass
            else:
                raise SystemExit(target + ": the check did not fail")
            case.gateway.validation_result = {"result": "valid", "errors": None}
        return stored(case, plans)
    finally:
        await case.asyncTearDown()


async def held(known: tuple[str, ...]) -> dict:
    """Steps under manual review that still hold their target, and an open
    plan; operation id and target of each are the made-up identifier."""

    from datetime import timedelta

    from ha_mcp_engineering.errors import HomeAssistantTimeoutError, HomeAssistantUnavailableError

    case = await configuration_case(known)
    read, write = case.gateway.read, case.gateway.write

    async def gone(*_target):
        raise HomeAssistantUnavailableError()

    async def no_answer(*call):
        case.gateway.read = gone
        return await write(*call)

    try:
        plans = {}
        for name, target in {**HELD, "open": OPEN_ID}.items():
            case.gateway.configs[("automation", target)] = automation(target, "before")
            plans[name] = made(await case.service.create_configuration_plan(
                title="Made-up title", description="Made-up change",
                operations=[operation(target, "after", target)],
            ))
            if name == "open":
                break
            await case.approve(plans[name])
            case.gateway.fail_write_target = ("automation", target)
            case.gateway.fail_write_exception = HomeAssistantTimeoutError()
            case.gateway.write = no_answer
            await case.service.apply(plans[name]["plan_id"], plans[name]["plan_hash"])
            case.moment += timedelta(minutes=40)
            await case.service.f3_runtime.recover_once("later")
            case.gateway.read, case.gateway.write = read, write
        holds = [row.key for row in case.service.f3_runtime.locks.records() if row.conflict_hold]
        if len(holds) != len(HELD):
            raise SystemExit(f"holds: {holds}")
        return stored(case, plans)
    finally:
        await case.asyncTearDown()


# With the field in Core's service list its value is not withheld. A withheld
# one is keyed per process and makes every plan stale after a restart.
SERVICES = [{"domain": "light", "services": {"turn_on": {"fields": {
    "brightness": {"selector": {"number": {"min": 0, "max": 255}}},
}}}}]


def helper_house(fixtures):
    """The release's helper harness with one automation that uses the helper."""

    class House(fixtures.InputBooleanServiceTestCase):
        def install(self, *, automation_id, **install):
            super().install(noise=False, extra={automation_id: fixtures.consumer(
                "Made-up", triggers=[{"trigger": "state", "entity_id": fixtures.ENTITY}],
                actions=[{
                    "action": "light.turn_on", "target": {"entity_id": "light.made_up"},
                    "data": {"brightness": 10},
                }],
            )}, **install)
            # As in the add-on. Without it the evidence is keyed per process.
            self.index.provider.secret = "made-up-installation-secret"
            inner = self.rest.request

            async def request(method, path, **kwargs):
                if method == "GET" and path == "/services":
                    return json.loads(json.dumps(SERVICES))
                return await inner(method, path, **kwargs)

            self.rest.request = request

    return House


async def helper(known: tuple[str, ...]) -> dict:
    """Helper plans whose dependency evidence names an automation, with an
    ordinary id and with one shaped like a token."""

    from tests import hamcp285_fixtures as fixtures

    class Case(helper_house(fixtures)):
        def runTest(self):
            """Only its set-up is used."""

    stores = {}
    for name in ("plain", "github"):
        case = Case()
        await case.asyncSetUp()
        try:
            case.service.sensitive_values = known
            created = await case.planned("on", automation_id=HELD[name])
            stores[name] = {
                "now": case.service.now().isoformat(), "plans": {"open": made(created["plan"])},
                "files": files(case.root / "plans"),
            }
        finally:
            await case.asyncTearDown()
    return stores


async def acknowledged(known: tuple[str, ...]) -> dict:
    """A plan that failed its checks when it was made, and its mark."""

    from ha_mcp_engineering.errors import GovernanceError
    from tests import test_governance

    class Case(test_governance.GovernanceTestCase):
        def runTest(self):
            """Only its set-up is used."""

    case = Case()
    await case.asyncSetUp()
    try:
        case.service.sensitive_values = known
        try:
            await case.service.create_plan(
                title="Made-up title", description="Made-up change",
                operation="create_automation", automation_id="failed_one",
                proposed_config={"trigger": []},
            )
        except GovernanceError as error:
            plan_id = error.details["resource_id"]
        else:
            raise SystemExit("the plan did not fail")
        kind = {"record_kind": "change_plan", "record_id": plan_id}
        view = case.service.inspect_governance_record(**kind)
        mark = case.service.acknowledge_governance_record(
            **kind, action="acknowledge", classification="historical_record",
            reason="Made-up reason", record_fingerprint=view["record_fingerprint"],
            principal="home_assistant_admin_ingress:made-up",
        )
        root = case.repository.root
        return {
            "now": case.service.now().isoformat(), "plans": {"failed": {"plan_id": plan_id}},
            "files": files(root), "view": view, "mark": mark,
        }
    finally:
        await case.asyncTearDown()


async def automation_v1(finds: dict[str, str], known: tuple[str, ...]) -> dict:
    """The older automation plan with its one operation."""

    from tests import test_hamcp191_families as families

    class Case(families._GovernanceHarness):
        def runTest(self):
            """Only its set-up is used."""

    stores = {}
    for name in UNDONE:
        case = Case()
        await case.asyncSetUp()
        try:
            case.service.sensitive_values = known
            created = made(await case.create("After " + finds[name]))
            root = case.repository.root
            stores[name] = {
                "now": case.service.now().isoformat(), "plans": {"open": created},
                "files": files(root),
            }
        finally:
            await case.asyncTearDown()
    return stores


async def dashboard(finds: dict[str, str], known: tuple[str, ...]) -> dict:
    """A dashboard plan, whose approval page shows its own projection."""

    from tests import test_hamcp191_batch3 as batch3

    class Case(batch3.DashboardArtifactOrderTests):
        def runTest(self):
            """Only its set-up is used."""

    stores = {}
    for name, text in finds.items():
        case = Case()
        await case.asyncSetUp()
        try:
            case.service.sensitive_values = known
            reply = await case.service.create_dashboard_update_plan(
                title="Title " + text, description="Bounded existing-dashboard update.",
                url_path="main-operations",
                patch_operations=[{
                    "operation_id": "rename", "operation": "replace", "path": "/title",
                    "value": "After " + text,
                }],
                expiration_minutes=30,
            )
            root = case.repository.root
            stores[name] = {
                "now": case.service.now().isoformat(), "plans": {"open": made(reply)},
                "files": files(root),
            }
        finally:
            await case.asyncTearDown()
    return stores


def write_stores() -> None:
    finds, known = json.load(sys.stdin)
    known = tuple(known)

    async def every() -> dict:
        return {
            "configuration": await configuration(finds, known),
            "checked": await checked(finds, known),
            "held": await held(known),
            "helper": await helper(known),
            "acknowledged": await acknowledged(known),
            "automation_v1": await automation_v1(finds, known),
            "dashboard": await dashboard(finds, known),
        }

    Path(sys.argv[2]).write_text(json.dumps(asyncio.run(every())), encoding="utf-8")


def main() -> None:
    sys.path.insert(0, str(ROOT))
    from tests.hamcp779_finder_corpus import KINDS, KNOWN, fixture_text

    commit = subprocess.run(
        ["git", "rev-parse", f"{COMMIT}^{{commit}}"], cwd=ROOT, capture_output=True, check=True,
        text=True,
    ).stdout.strip()
    archive = subprocess.run(
        ["git", "archive", commit], cwd=ROOT, capture_output=True, check=True
    ).stdout
    finds = {name: text for name, (text, _secret, old) in KINDS.items() if not old}
    with tempfile.TemporaryDirectory() as directory:
        tree = Path(directory) / "tree"
        with tarfile.open(fileobj=io.BytesIO(archive)) as tar:
            tar.extractall(tree, filter="data")
        written = Path(directory) / "stores.json"
        subprocess.run(
            [sys.executable, "-B", "-P", str(Path(__file__).resolve()), "--in-tree", str(written)],
            input=json.dumps([finds, KNOWN]), text=True, check=True, cwd=tree,
            stdout=subprocess.DEVNULL, stderr=None,
            env={
                "PATH": os.environ.get("PATH", ""), "TMPDIR": directory,
                "PYTHONPATH": os.pathsep.join(
                    str(path) for path in (tree, tree / "hass_mcp_engineering_beta", tree / "tests")
                ),
            },
        )
        stores = json.loads(written.read_text(encoding="utf-8"))
    body = fixture_text(json.dumps(
        {"commit": commit, "generator": "tests/generate_hamcp779_stored_plans.py", "stores": stores},
        ensure_ascii=True, indent=0, sort_keys=True,
    ) + "\n")
    FIXTURE.write_text(body, encoding="utf-8")
    print(len(body), hashlib.sha256(body.encode()).hexdigest())


if __name__ == "__main__":
    write_stores() if "--in-tree" in sys.argv else main()
