"""HAMCP-308: ``bound_cause`` never reaches approval material (Q-C4a = A).

The read tools (``configuration_integrity_analysis``,
``entity_dependency_analysis``) gain ``bound_cause`` and ``extraction_reason``
on each ``bounded_sources`` entry. The helper-dependency governance path does
not: ``governance/helper_dependency._bounded_sources`` leaves both out, so the
binding, the plan baseline and the ``plan_hash`` stay byte-identical to the
code before HAMCP-308.

An over-bound synthetic house (one automation whose target list holds an
entity ID past ``MAX_OBLIGATION_VALUE_BYTES``, plus the HAMCP-226 template
bound) is read through the real dependency provider and index. A real
governance service plans an input_boolean and an input_select change against
it. The plan hashes and the bound dependency bindings must equal the golden
values the code before HAMCP-308 produced.

The golden file is generated with ``--generate`` by the code before this
change and must not be edited by hand. The plan ID, the clock and the
per-process effect-digest keys are pinned so that the hash is reproducible.
"""

from __future__ import annotations

from datetime import datetime, timezone
import json
from pathlib import Path
import subprocess
import sys
import unittest
from unittest import mock
import uuid

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "hass_mcp_engineering_beta"))
sys.path.insert(0, str(ROOT / "tests"))
sys.path.insert(0, str(ROOT))

from ha_mcp_engineering.governance import input_select_dependency as isd  # noqa: E402
from ha_mcp_engineering.governance import risk  # noqa: E402
from ha_mcp_engineering.governance.helper_dependency import HelperDependencyRiskService  # noqa: E402
from ha_mcp_engineering.governance.input_boolean_dependency import (  # noqa: E402
    assess_input_boolean_dependency_risk,
)
from ha_mcp_engineering.governance.normalize import stable_hash  # noqa: E402

import hamcp145_input_select_fixtures as select_fixtures  # noqa: E402
import test_beta37_exact_helper_state as b37  # noqa: E402
import test_hamcp226_named_sources as h  # noqa: E402

GOLDEN = Path(__file__).with_name("fixtures") / "hamcp308" / "approval_material_golden.json"
NOW = datetime(2026, 8, 13, 12, 0, tzinfo=timezone.utc)
PLAN_ID = uuid.UUID(int=0x308)
# The six keys a bounded_sources entry carried before HAMCP-308.
ENTRY_KEYS = {"source_type", "source_id", "source_entity_id", "reason_code", "bound", "bound_value"}
NEW_KEYS = {"bound_cause", "extraction_reason"}


def over_bound_house(target: str, service: str, data=None):
    """The HAMCP-226 house plus one automation over the per-value bound."""

    long_id = target.split(".", 1)[0] + "." + "z" * 140
    action = {"service": service, "target": {"entity_id": [long_id, target]}}
    if data is not None:
        action["data"] = data
    over = h.automation(
        "over_bound", "Over bound",
        {"id": "over_bound", "alias": "Over bound",
         "trigger": [{"platform": "time", "at": "05:00:00"}],
         "action": [action]},
    )
    return h.house(over_bound=over)


def pinned():
    """The plan ID and the per-process effect-digest keys, fixed."""

    stack = [
        mock.patch.object(uuid, "uuid4", return_value=PLAN_ID),
        mock.patch.object(risk, "_PROCESS_EFFECT_DIGEST_KEY", b"\x30" * 32),
        mock.patch.object(risk, "_PROCESS_WITHHELD_DIGEST_KEY", b"\x31" * 32),
    ]
    return stack


class _Pinned:
    def __enter__(self):
        self.patches = pinned()
        for item in self.patches:
            item.start()
        return self

    def __exit__(self, *exc):
        for item in reversed(self.patches):
            item.stop()
        return False


def record(created, service):
    plan = created["plan"]
    saved = service._load(plan["plan_id"])
    binding = saved.operational.baseline["dependency_risk"]
    return {
        "plan_id": plan["plan_id"],
        "plan_hash": plan["plan_hash"],
        "recomputed_plan_hash": service.plan_hash(saved),
        "dependency_risk_hash": stable_hash(binding),
        "bounded_sources": binding["bounded_sources"],
        "bounded_source_total": binding["bounded_source_total"],
    }


class InputBooleanApprovalMaterialTests(unittest.IsolatedAsyncioTestCase):
    """The input_boolean plan over an over-bound house (real index)."""

    HELPER = "input_boolean.beta37_exact_action"

    async def asyncSetUp(self):
        import tempfile
        from ha_mcp_engineering.audit import AuditLogger
        from ha_mcp_engineering.f3_runtime.runtime import F3RuntimeIntegration
        from ha_mcp_engineering.governance.service import ChangeGovernanceService
        from ha_mcp_engineering.governance.storage import ChangePlanRepository
        from ha_mcp_engineering.request_context import begin_request

        self.temp = tempfile.TemporaryDirectory()
        root = Path(self.temp.name)
        self.helper = b37.FakeHelperStateGateway()
        rest, websocket = over_bound_house(self.HELPER, "input_boolean.turn_on")
        rest.states.append({"entity_id": self.HELPER, "state": "off",
                            "last_changed": h.CHANGED, "attributes": {}})
        self.index, _provider = await h.build(rest, websocket)

        async def reader(entity_id, *, refresh=True, fenced=False):
            return await assess_input_boolean_dependency_risk(
                self.index, entity_id, refresh=refresh, fenced=fenced
            )

        self.service = ChangeGovernanceService(
            ChangePlanRepository(root / "plans"),
            b37.UnusedLegacyGateway(),
            AuditLogger(str(root / "audit.jsonl"), "synthetic-hamcp308-secret"),
            now=lambda: NOW,
            helper_state_gateway=self.helper,
            helper_dependency_risk_reader=reader,
        )
        self.telemetry, self.context = begin_request("hamcp308-input-boolean")
        self.telemetry.caller_id = "mcp-requester"
        self.runtime = F3RuntimeIntegration(
            service=self.service,
            storage_root=str(root / "plans"),
            configuration_gateway=b37.UnusedConfigurationGateway(),
            backup_gateway=None,
            lifecycle_gateway=None,
            helper_state_gateway=self.helper,
            provider_identity_reader=b37.forbidden_upstream_identity,
            retention_days=90,
        )
        self.service.f3_runtime = self.runtime
        await self.runtime.recover_once("startup")

    async def asyncTearDown(self):
        from ha_mcp_engineering.request_context import end_request

        end_request(self.context)
        self.temp.cleanup()

    async def observe(self):
        with _Pinned():
            created = await self.service.create_helper_state_plan(
                entity_id=self.HELPER, desired_state="on"
            )
        return record(created, self.service)

    async def test_plan_hash_and_binding_equal_the_code_before_hamcp308(self):
        self.assertEqual(_golden("input_boolean"), await self.observe())

    async def test_generate(self):
        if _CAPTURE is None:
            self.skipTest("only with --generate")
        _CAPTURE["input_boolean"] = await self.observe()

    async def test_the_house_is_over_bound_and_the_entries_carry_no_cause(self):
        observed = await self.observe()
        reasons = {item["reason_code"] for item in observed["bounded_sources"]}
        self.assertIn("obligation_value_limit_exceeded", reasons)
        for entry in observed["bounded_sources"]:
            self.assertEqual(ENTRY_KEYS, set(entry))


class InputSelectApprovalMaterialTests(select_fixtures.InputSelectServiceTestCase):
    """The input_select plan over an over-bound house (real index)."""

    async def asyncSetUp(self):
        await super().asyncSetUp()
        entity = select_fixtures.ENTITY
        rest, websocket = over_bound_house(
            entity, "input_select.select_option", {"option": "Away"}
        )
        rest.states.append({"entity_id": entity, "state": "Home",
                            "last_changed": h.CHANGED,
                            "attributes": {"options": select_fixtures.OPTIONS}})
        self.index, _provider = await h.build(rest, websocket)

        async def reader(entity_id, *, refresh=True, fenced=False):
            evidence = await HelperDependencyRiskService(
                self.index, binding_builder=isd.build_input_select_dependency_binding
            ).assess(entity_id, refresh=refresh, fenced=fenced)
            self.assertEqual(
                isd.INPUT_SELECT_DEPENDENCY_MODEL, evidence["binding"].get("model")
            )
            return evidence

        self.service.input_select_dependency_risk_reader = reader
        self.service.now = lambda: NOW

    async def observe(self):
        with _Pinned():
            created = await self.create_select("Away")
        return record(created, self.service)

    async def test_plan_hash_and_binding_equal_the_code_before_hamcp308(self):
        self.assertEqual(_golden("input_select"), await self.observe())

    async def test_generate(self):
        if _CAPTURE is None:
            self.skipTest("only with --generate")
        _CAPTURE["input_select"] = await self.observe()

    async def test_the_house_is_over_bound_and_the_entries_carry_no_cause(self):
        observed = await self.observe()
        reasons = {item["reason_code"] for item in observed["bounded_sources"]}
        self.assertIn("obligation_value_limit_exceeded", reasons)
        for entry in observed["bounded_sources"]:
            self.assertEqual(ENTRY_KEYS, set(entry))


# Set only by --generate: test_generate stores what it observes here.
_CAPTURE: dict | None = None


def _golden(key: str) -> dict:
    if _CAPTURE is not None:
        raise unittest.SkipTest("generating")
    return json.loads(GOLDEN.read_text(encoding="utf-8"))[key]


def _generate() -> None:
    """Run both plans on the checked-out code and write the golden file."""

    global _CAPTURE
    _CAPTURE = {}
    suite = unittest.TestSuite(
        [
            InputBooleanApprovalMaterialTests("test_generate"),
            InputSelectApprovalMaterialTests("test_generate"),
        ]
    )
    outcome = unittest.TextTestRunner(verbosity=2).run(suite)
    if not outcome.wasSuccessful() or set(_CAPTURE) != {"input_boolean", "input_select"}:
        raise SystemExit("generation failed; golden not written")
    head = subprocess.run(
        ["git", "rev-parse", "HEAD"], cwd=ROOT, capture_output=True, text=True, check=True
    ).stdout.strip()
    GOLDEN.parent.mkdir(parents=True, exist_ok=True)
    GOLDEN.write_text(
        json.dumps(
            {
                "provenance": {
                    "generated_by": "python tests/test_hamcp308_approval_material.py --generate",
                    "source_commit": head,
                    "note": "Generated by the code before HAMCP-308; never edit by hand.",
                },
                **_CAPTURE,
            },
            indent=2,
            sort_keys=True,
        )
        + "\n",
        encoding="utf-8",
    )
    print("wrote", GOLDEN)


if __name__ == "__main__":
    if "--generate" in sys.argv:
        _generate()
    else:
        unittest.main()
