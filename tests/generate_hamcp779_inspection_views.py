"""Write ``tests/fixtures/hamcp779_inspection_views.json``: what release
beta.25 answers when it inspects stored plans and tasks.

    python tests/generate_hamcp779_inspection_views.py

``fingerprints`` holds the fingerprint of each plan and task in
``hamcp779_stored_plans.json``, and of one plan with 65 more approval events.
``rejected`` is a store with one rejected plan and the mark an administrator
set on it while a configured value equal to the name of its rejection event
hid that name. The exact tree of the release is taken from Git into a
temporary directory and its own code and test harness answer and write, in a
process of their own; no value is changed afterwards. The id of the rejected
plan is random, so a second run gives other bytes of the same shape; the
fingerprints stay. The test module holds the sha256 of the file. Every value
is made up.
"""

from __future__ import annotations

import asyncio
from datetime import datetime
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
STORED = ROOT / "tests/fixtures/hamcp779_stored_plans.json"
FIXTURE = ROOT / "tests/fixtures/hamcp779_inspection_views.json"
EVENT = "external_approval_rejected"
ADMIN = "home_assistant_admin_ingress:made-up"
MORE = 65


def stores_of(node: dict, name: str = "") -> list[tuple[str, dict]]:
    """Each store of the stored plans, by its name."""

    if "files" in node:
        return [(name, node)]
    return [
        found for key, value in node.items()
        for found in stores_of(value, f"{name}/{key}" if name else key)
    ]


def written(root: Path, store: dict) -> Path:
    for name, text in store["files"].items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    return root


def service_over(root: Path, now: str, known: tuple[str, ...]):
    """The service of the code that runs, over a store."""

    from ha_mcp_engineering.audit import AuditLogger
    from ha_mcp_engineering.governance.service import ChangeGovernanceService
    from ha_mcp_engineering.governance.storage import ChangePlanRepository

    return ChangeGovernanceService(
        ChangePlanRepository(root), None,
        AuditLogger(str(root.parent / "audit.jsonl"), "made-up-access-secret"),
        now=lambda: datetime.fromisoformat(now), sensitive_values=known,
    )


def fingerprints(root: Path, now: str, known: tuple[str, ...]) -> dict[str, str]:
    """The fingerprint of every plan and task of a store."""

    service = service_over(root, now, known)
    answers = {}
    for path in sorted(root.rglob("*.json")):
        folder = path.parent.relative_to(root).as_posix()
        if folder in {".", "operational-administration-v3"}:
            kind, record = "change_plan", path.stem
        elif folder == "execution-tasks-v1":
            kind, record = "execution_task", path.stem.partition(".")[2]
        else:
            continue
        view = service.inspect_governance_record(record_kind=kind, record_id=record)
        answers[f"{kind}:{record}"] = view["record_fingerprint"]
    return answers


def longer(root: Path, now: str, known: tuple[str, ...], record: str) -> str:
    """The fingerprint of a plan with more approval events than are shown."""

    service = service_over(root, now, known)
    plan = service.repository.get(record)
    for _ in range(MORE):
        service._record(plan, "external_approval_viewed", "success")
    service.repository.save(plan)
    view = service.inspect_governance_record(record_kind="change_plan", record_id=record)
    return view["record_fingerprint"]


async def rejected(known: tuple[str, ...]) -> dict:
    """A plan rejected on the approval page, marked while the name was hidden."""

    from tests import test_governance

    class Case(test_governance.GovernanceTestCase):
        def runTest(self):
            """Only its set-up is used."""

    case = Case()
    await case.asyncSetUp()
    try:
        service = case.service
        service.sensitive_values = known
        created = await case.update_plan()
        plan_id, plan_hash = created["plan_id"], created["plan_hash"]
        pending = service.approve(plan_id, plan_hash)
        _, csrf = await service.issue_external_csrf(plan_id, pending["challenge_id"])
        await service.decide_external_approval(
            plan_id=plan_id, challenge_id=pending["challenge_id"],
            expected_plan_hash=plan_hash, approval_kind=pending["approval_kind"],
            csrf_nonce=csrf, decision="reject", approver_principal=ADMIN,
        )
        service.sensitive_values = (*known, EVENT)
        kind = {"record_kind": "change_plan", "record_id": plan_id}
        view = service.inspect_governance_record(**kind)
        mark = service.acknowledge_governance_record(
            **kind, action="acknowledge", classification="historical_record",
            reason="Made-up reason", record_fingerprint=view["record_fingerprint"],
            principal=ADMIN,
        )
        root = case.repository.root
        return {
            "now": service.now().isoformat(), "plans": {"rejected": {"plan_id": plan_id}},
            "files": {
                path.relative_to(root).as_posix(): path.read_text(encoding="utf-8")
                for path in sorted(root.rglob("*")) if path.is_file() and path.stat().st_size
            },
            "view": view, "mark": mark,
        }
    finally:
        await case.asyncTearDown()


def answer() -> None:
    stores, known, record = json.load(sys.stdin)
    known = tuple(known)
    found: dict[str, dict[str, str]] = {}
    with tempfile.TemporaryDirectory() as directory:
        for index, (name, store) in enumerate(stores):
            root = written(Path(directory) / str(index) / "plans", store)
            found[name] = fingerprints(root, store["now"], known)
            if name == "acknowledged":
                found["longer"] = {
                    f"change_plan:{record}": longer(root, store["now"], known, record)}
    body = {"fingerprints": found, "rejected": asyncio.run(rejected(known))}
    Path(sys.argv[2]).write_text(json.dumps(body), encoding="utf-8")


def main() -> None:
    sys.path.insert(0, str(ROOT))
    from tests.hamcp779_finder_corpus import KNOWN, fixture_text

    commit = subprocess.run(
        ["git", "rev-parse", f"{COMMIT}^{{commit}}"], cwd=ROOT, capture_output=True, check=True,
        text=True,
    ).stdout.strip()
    archive = subprocess.run(
        ["git", "archive", commit], cwd=ROOT, capture_output=True, check=True
    ).stdout
    stores = json.loads(STORED.read_text(encoding="utf-8"))["stores"]
    asked = [stores_of(stores), KNOWN, stores["acknowledged"]["plans"]["failed"]["plan_id"]]
    with tempfile.TemporaryDirectory() as directory:
        tree = Path(directory) / "tree"
        with tarfile.open(fileobj=io.BytesIO(archive)) as tar:
            tar.extractall(tree, filter="data")
        out = Path(directory) / "views.json"
        subprocess.run(
            [sys.executable, "-B", "-P", str(Path(__file__).resolve()), "--in-tree", str(out)],
            input=json.dumps(asked), text=True, check=True, cwd=tree,
            stdout=subprocess.DEVNULL, stderr=None,
            env={
                "PATH": os.environ.get("PATH", ""), "TMPDIR": directory,
                "PYTHONPATH": os.pathsep.join(
                    str(path) for path in (tree, tree / "hass_mcp_engineering_beta", tree / "tests")
                ),
            },
        )
        views = json.loads(out.read_text(encoding="utf-8"))
    body = fixture_text(json.dumps(
        {"commit": commit, "generator": "tests/generate_hamcp779_inspection_views.py", **views},
        ensure_ascii=True, indent=0, sort_keys=True,
    ) + "\n")
    FIXTURE.write_text(body, encoding="utf-8")
    print(len(body), hashlib.sha256(body.encode()).hexdigest())


if __name__ == "__main__":
    if sys.argv[1:2] == ["--in-tree"]:
        answer()
    else:
        main()
