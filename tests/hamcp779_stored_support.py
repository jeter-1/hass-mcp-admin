"""Opens the plan stores that release beta.25 wrote for HAMCP-779.

``tests/generate_hamcp779_stored_plans.py`` made the fixture with the release's
own code. Every value in it is made up.
"""

from __future__ import annotations

from datetime import datetime, timedelta
import hashlib
import html
import json
from pathlib import Path
import re

import httpx

from approval_identity_support import admin_verifier
from hamcp779_finder_corpus import KINDS, KNOWN
import test_f3_runtime_integration as f3_support
from test_beta25_external_approval import RuntimeShim
from test_dev14_configuration_plans import ConfigurationPlanTestCase

from ha_mcp_engineering import secret_set
from ha_mcp_engineering.approval_web import create_approval_application
from ha_mcp_engineering.audit import AuditLogger
from ha_mcp_engineering.governance.service import ChangeGovernanceService
from ha_mcp_engineering.governance.storage import ChangePlanRepository

FIXTURE = Path(__file__).resolve().parent / "fixtures/hamcp779_stored_plans.json"
SHA256 = "f86254603f2460cb9dc872dfc327eaf4357388715fe3d499862ab915dae5ab6d"
FINDS = {name: text for name, (text, _secret, old) in KINDS.items() if not old}
SECRETS = {name: KINDS[name][1] for name in FINDS}
HEADERS = {
    "X-Ingress-Path": "/api/hassio_ingress/testtoken123", "X-Remote-User-Id": "ha-user-1",
}
_RAW = FIXTURE.read_bytes()
STORES = json.loads(_RAW)["stores"]
# One find of each family.
UNDONE = ("wrapped", "github", "generated_path")


def fixture_sha256() -> str:
    return hashlib.sha256(_RAW).hexdigest()


def squashed(text: str) -> str:
    return "".join(text.split())


def holds(output: str, name: str) -> bool:
    """Whether the secret of a find stands in an answer, spaced in any way,
    as HTML or as JSON."""

    secret = squashed(SECRETS[name])
    plain = html.unescape(output)
    for text in (output, plain, plain.replace("\\n", "\n").replace("\\t", "\t")):
        if secret in squashed(text):
            return True
    return False


def files(root: Path) -> dict[str, bytes]:
    return {
        path.relative_to(root).as_posix(): path.read_bytes()
        for path in sorted(root.rglob("*")) if path.is_file() and path.stat().st_size
    }


def fields(page: str) -> dict[str, str]:
    """The hidden fields of a page's forms; of a name used twice the last."""

    return {
        key: html.unescape(value)
        for key, value in re.findall(r'name="([^"]+)" value="([^"]*)"', page)
    }


class StoredCase(ConfigurationPlanTestCase):
    """A service of the present code over a store the release wrote."""

    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        self.addCleanup(secret_set.reset)
        self.configure(KNOWN)

    def configure(self, known: tuple[str, ...]) -> None:
        self.known = known
        secret_set.configure(known)

    async def open(self, store: dict, root: Path | None = None, *, start: bool = True) -> None:
        self.plans = store["plans"]
        # One minute after the release left the store.
        self.moment = datetime.fromisoformat(store["now"]) + timedelta(minutes=1)
        self.store = root or self.root / "stored"
        if not self.store.exists():
            for name, text in store["files"].items():
                path = self.store / name
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(text, encoding="utf-8")
        self.gateway.configs.clear()
        for kind, target, body in store.get("house", ()):
            self.gateway.configs[(kind, target)] = json.loads(json.dumps(body))
        self.serve()
        if start:
            await self.runtime.recover_once("startup")

    def serve(self) -> None:
        self.repository = ChangePlanRepository(self.store)
        self.service = ChangeGovernanceService(
            self.repository, self.gateway,
            AuditLogger(str(self.audit_path), "dev14-test-access-secret"),
            now=lambda: self.moment, sensitive_values=self.known,
        )
        self.runtime = f3_support.F3RuntimeIntegration(
            service=self.service, storage_root=str(self.store),
            configuration_gateway=f3_support._ExactFakeConfigurationGateway(self.gateway),
            backup_gateway=None, lifecycle_gateway=None,
            provider_identity_reader=f3_support._provider_identity, retention_days=90,
        )
        self.service.f3_runtime = self.runtime
        # The panel keeps its one-time tokens for as long as it runs.
        self.app = create_approval_application(
            RuntimeShim(self.service), administrator_verifier=admin_verifier()
        )

    def plan_file(self, plan_id: str) -> Path:
        [path] = [
            path for path in self.store.rglob(plan_id + ".json")
            if not any(
                part == "dashboard_artifacts" or part.startswith("f3-")
                for part in path.relative_to(self.store).parts
            )
        ]
        return path

    def writes(self) -> list:
        return [call for call in self.gateway.calls if call[0] == "write"]

    def panel(self) -> httpx.AsyncClient:
        return httpx.AsyncClient(
            transport=httpx.ASGITransport(app=self.app, client=("172.30.32.2", 12345)),
            base_url="http://panel.invalid", headers=HEADERS,
        )

    async def page(self, created: dict) -> str:
        self.service.approve(created["plan_id"], created["plan_hash"])
        async with self.panel() as client:
            answer = await client.get(f"/plans/{created['plan_id']}")
        self.assertEqual(answer.status_code, 200, answer.text[:600])
        return answer.text

    async def press(self, created: dict, page: str, decision: str = "approve") -> httpx.Response:
        form = fields(page)
        async with self.panel() as client:
            return await client.post(f"/plans/{created['plan_id']}/{decision}", data=form)
