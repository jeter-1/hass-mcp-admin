"""HAMCP-579: service names are checked against the Core service list.

The extracted service names live in a side field of the dependency snapshot.
The field is outside ``snapshot_fingerprint``: the fingerprint, the prepared
integrity snapshot hashes and the helper-dependency approval binding are the
values a stored approval is checked against, so adding a check must not move
them for a home whose configuration did not change.

``tests/fixtures/hamcp579/index_identity_golden.json`` was written by the code
at the commit it names, before this change, with
``python tests/test_hamcp579_service_names.py --generate``. It must not be
edited by hand.

Every value is synthetic. No live dependency is used.
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
import sys
import unittest


ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "hass_mcp_engineering_beta"), str(ROOT / "tests"), str(ROOT)]

from tests.hamcp209_fixtures import record  # noqa: E402
from tests.hamcp212_fixtures import script  # noqa: E402
from tests.test_hamcp482_integrity_scripts_templates import Harness, home, sequence, ui_scripts  # noqa: E402


GOLDEN = ROOT / "tests" / "fixtures" / "hamcp579" / "index_identity_golden.json"
MISSING_SERVICE = "synthetic_domain_579.synthetic_missing_service"
MISSING_DEVICE = "synthetic_device_579"
# The six finding types the tip (79574858) reports. A query naming exactly
# these is validated to the same list the tip's default query was.
TIP_FINDING_TYPES = [
    "missing_entity_reference",
    "disabled_entity_reference",
    "registry_only_entity_reference",
    "unavailable_entity_reference",
    "orphan_registry_candidate",
    "unresolved_dynamic_reference",
]


def identity_scripts():
    """The shipped scripts plus one that calls a service and names a device."""

    return [*ui_scripts(), script("synthetic_identity_579", sequence(
        {"action": MISSING_SERVICE},
        {"action": "light.turn_on", "target": {"device_id": MISSING_DEVICE}},
    ))]


async def prepared(harness, **query) -> dict:
    """Run one first-page query; return its first page and prepared snapshot."""

    before = set(harness.service.pagination_snapshots._values)
    reply = await harness.integrity(limit=1, **query)
    added = [
        value for key, value in harness.service.pagination_snapshots._values.items()
        if key not in before
    ]
    assert len(added) == 1, "the first page must have stored one prepared snapshot"
    stored = added[0]
    return {
        "query_fingerprint": stored.query_fingerprint,
        "evidence_fingerprint": stored.evidence_fingerprint,
        "index_fingerprint": stored.index_fingerprint,
        "diagnostic_fingerprint": stored.diagnostic_fingerprint,
        "first_page_finding_ids": [item["finding_id"] for item in reply.data["findings"]],
    }


async def capture(harness: "Harness") -> dict:
    """The identity values a stored approval or cursor is checked against."""

    from ha_mcp_engineering.governance.helper_dependency import (
        build_helper_dependency_risk_binding,
    )
    from ha_mcp_engineering.governance.normalize import stable_hash

    await harness.setup_home(home(scripts=identity_scripts()))
    snapshot = harness.index.snapshot
    targets = sorted({item.target_entity_id for item in snapshot.findings})[:3]
    bindings = {
        entity_id: stable_hash(build_helper_dependency_risk_binding(
            snapshot, entity_id=entity_id, index_metadata={}
        ))
        for entity_id in targets
    }
    return {
        "snapshot_fingerprint": snapshot.fingerprint,
        "snapshot_generation": snapshot.generation,
        "finding_count": len(snapshot.findings),
        "helper_dependency_binding_hashes": bindings,
        # A query that names the tip's six types: every identity of its
        # prepared snapshot and its first page must be unchanged.
        "tip_types_query": await prepared(harness, finding_types=TIP_FINDING_TYPES),
        # The default query: at the tip it names exactly those six types.
        "default_query": await prepared(harness),
    }


class IdentityUnchangedTests(unittest.IsolatedAsyncioTestCase):
    """The side field must not move any value a stored approval is bound to."""

    async def asyncSetUp(self):
        self.harness = Harness()
        await self.harness.asyncSetUp()
        self.addAsyncCleanup(self.harness.asyncTearDown)

    async def test_identity_values_equal_those_written_by_the_tip_code(self):
        golden = json.loads(GOLDEN.read_text())
        self.assertRegex(golden["provenance"]["source_commit"], r"^[0-9a-f]{40}$")
        now = await capture(self.harness)
        expected = dict(golden["values"])
        default, default_now = expected.pop("default_query"), now.pop("default_query")
        self.assertEqual(expected, now)
        # The default query names every finding type, and a new type changes
        # that list, so only its query fingerprint may differ from the tip's;
        # every identity of the evidence it was built from is unchanged.
        self.assertNotEqual(default.pop("query_fingerprint"), default_now.pop("query_fingerprint"))
        default.pop("first_page_finding_ids")
        default_now.pop("first_page_finding_ids")
        self.assertEqual(default, default_now)



PRESENT_SERVICE = "light.turn_on"
TEMPLATED_SERVICE = "{{ states('input_text.synthetic_service_579') }}"


def service_automation(slug, *steps, state="on"):
    return record(f"automation.{slug}", {
        "id": slug, "alias": f"Synthetic {slug}",
        "trigger": [{"platform": "state", "entity_id": "binary_sensor.synthetic_door"}],
        "action": list(steps),
    }, state=state)


def service_home(*automation_rows, scripts=()):
    ha = home(scripts=list(scripts))
    ha.automations = {item["entity_id"]: item for item in automation_rows}
    return ha


def missing_services(reply):
    return [item for item in reply.data["findings"]
            if item["finding_type"] == "missing_service_reference"]


class ServiceNameTests(Harness):
    """A missing service is found; a present one is not; a template is never guessed."""

    async def run_automations(self, *steps, state="on", **query):
        await self.setup_home(service_home(service_automation("synthetic_a579", *steps, state=state)))
        return await self.integrity(source_types=["automation"], **query)

    async def test_a_missing_service_is_found_with_its_path_and_state(self):
        reply = await self.run_automations({"action": MISSING_SERVICE})
        found = missing_services(reply)
        self.assertEqual([MISSING_SERVICE], [item["target_service"] for item in found])
        self.assertEqual("high", found[0]["severity"])
        self.assertEqual("automation", found[0]["source_type"])
        self.assertEqual("read", reply.data["service_name_check"]["service_list"])

    async def test_the_legacy_service_key_is_read_the_same_way(self):
        reply = await self.run_automations({"service": MISSING_SERVICE})
        self.assertEqual([MISSING_SERVICE], [item["target_service"] for item in missing_services(reply)])

    async def test_a_disabled_automation_is_medium(self):
        reply = await self.run_automations({"action": MISSING_SERVICE}, state="off")
        self.assertEqual(["medium"], [item["severity"] for item in missing_services(reply)])

    async def test_a_present_service_is_not_flagged(self):
        reply = await self.run_automations({"action": PRESENT_SERVICE})
        self.assertEqual([], missing_services(reply))
        row = reply.data["service_name_check"]["sources"]["automation"]
        self.assertEqual(1, row["literal_references"])
        self.assertEqual("checked", row["coverage"])

    async def test_a_name_differing_only_in_case_is_matched_to_the_registered_name(self):
        reply = await self.run_automations({"action": "Light.Turn_On"})
        self.assertEqual([], missing_services(reply))

    async def test_a_templated_name_is_not_checkable_and_never_guessed(self):
        reply = await self.run_automations({"action": TEMPLATED_SERVICE})
        self.assertEqual([], missing_services(reply))
        check = reply.data["service_name_check"]
        self.assertEqual(1, check["sources"]["automation"]["not_checkable"]["dynamic"])
        self.assertEqual(0, check["sources"]["automation"]["literal_references"])
        self.assertIs(False, check["dynamic_names_inferred"])
        # The entity the template reads is an ordinary entity reference; no
        # finding carries a service name for it.
        self.assertNotIn("target_service", json.dumps(reply.data["findings"]))

    async def test_a_malformed_or_ambiguous_name_is_not_checkable(self):
        reply = await self.run_automations(
            {"action": "no_dot_here"},
            {"action": MISSING_SERVICE, "service": PRESENT_SERVICE},
        )
        self.assertEqual([], missing_services(reply))
        counts = reply.data["service_name_check"]["sources"]["automation"]["not_checkable"]
        self.assertEqual(1, counts["malformed"])
        self.assertEqual(1, counts["ambiguous"])

    async def test_nested_actions_are_reached_and_a_disabled_step_is_skipped(self):
        reply = await self.run_automations(
            {"choose": [{"conditions": [], "sequence": [{"action": MISSING_SERVICE}]}],
             "default": [{"action": PRESENT_SERVICE}]},
            {"action": "synthetic_domain_579.synthetic_disabled", "enabled": False},
            {"repeat": {"count": 2, "sequence": [{"action": "synthetic_domain_579.synthetic_repeat"}]}},
        )
        self.assertEqual(
            [MISSING_SERVICE, "synthetic_domain_579.synthetic_repeat"],
            sorted(item["target_service"] for item in missing_services(reply)),
        )

    async def test_a_service_name_inside_data_or_target_is_not_a_call(self):
        reply = await self.run_automations(
            {"action": PRESENT_SERVICE, "target": {"entity_id": "light.synthetic_kitchen"},
             "data": {"action": MISSING_SERVICE, "service": MISSING_SERVICE}},
        )
        self.assertEqual([], missing_services(reply))

    async def test_an_unavailable_service_list_yields_no_finding_and_says_so(self):
        await self.setup_home(service_home(service_automation("synthetic_b579", {"action": MISSING_SERVICE})))
        inner = self.rest.request

        async def request(method, path, *args, **kwargs):
            if method == "GET" and str(path) == "/services":
                raise RuntimeError("synthetic service list failure")
            return await inner(method, path, *args, **kwargs)

        self.rest.request = request
        reply = await self.integrity(source_types=["automation"])
        self.assertEqual([], missing_services(reply))
        self.assertEqual("unavailable", reply.data["service_name_check"]["service_list"])

    async def test_the_list_is_not_read_when_the_type_is_not_selected(self):
        await self.setup_home(service_home(service_automation("synthetic_c579", {"action": MISSING_SERVICE})))
        before = self.ha.rest_counts["services"]
        reply = await self.integrity(source_types=["automation"], finding_types=TIP_FINDING_TYPES)
        self.assertEqual(before, self.ha.rest_counts["services"])
        self.assertEqual([], missing_services(reply))
        self.assertEqual("not_requested", reply.data["service_name_check"]["service_list"])

    async def test_the_selected_type_alone_reads_the_list_once(self):
        await self.setup_home(service_home(service_automation("synthetic_d579", {"action": MISSING_SERVICE})))
        before = self.ha.rest_counts["services"]
        reply = await self.integrity(
            source_types=["automation"], finding_types=["missing_service_reference"])
        self.assertEqual(before + 1, self.ha.rest_counts["services"])
        self.assertEqual(1, len(missing_services(reply)))

    async def test_no_write_is_sent(self):
        await self.run_automations({"action": MISSING_SERVICE})
        self.assertEqual(
            [], [item for item in self.rest.sent if item[0] not in {"GET"}])

    async def test_a_service_finding_is_compact_and_names_its_service(self):
        reply = await self.run_automations({"action": MISSING_SERVICE}, detail_level="compact")
        self.assertEqual(
            [MISSING_SERVICE], [item.get("target_service") for item in missing_services(reply)])


class ConsumerListTests(Harness):
    """Service findings never become consumers of an entity."""

    async def test_entity_dependency_analysis_lists_no_service_finding(self):
        from ha_mcp_engineering.dependency.service import EntityDependencyAnalysisService

        await self.setup_home(service_home(service_automation(
            "synthetic_e579",
            {"action": MISSING_SERVICE, "target": {"entity_id": "light.synthetic_kitchen"}},
        )))
        analysis = EntityDependencyAnalysisService(self.index)
        reply = await analysis.analyze(entity_id="light.synthetic_kitchen")
        text = json.dumps(reply.data, default=str)
        self.assertNotIn(MISSING_SERVICE, text)
        self.assertNotIn("missing_service_reference", text)

    async def test_the_snapshot_findings_carry_no_service_name(self):
        await self.setup_home(service_home(service_automation(
            "synthetic_f579", {"action": MISSING_SERVICE})))
        self.assertNotIn(MISSING_SERVICE, json.dumps(
            [vars(item) for item in self.index.snapshot.findings], default=str))
        self.assertTrue(self.index.snapshot.service_references.references)


class FingerprintExclusionTests(Harness):
    """The service names are a side field: no change to them moves the fingerprint."""

    async def fingerprint_with(self, service_references, ha):
        from dataclasses import replace as replaced

        await self.setup_home(ha)
        inner = self.index.provider.scan

        async def scan():
            return replaced(await inner(), service_references=service_references)

        self.index.provider.scan = scan
        await self.index.get(refresh=True)
        return self.index.snapshot

    async def test_changing_the_service_names_does_not_move_the_fingerprint(self):
        from ha_mcp_engineering.dependency.models import ServiceReference, ServiceReferences

        ha = service_home(service_automation("synthetic_g579", {"action": PRESENT_SERVICE}))
        none = await self.fingerprint_with(None, ha)
        empty = await self.fingerprint_with(ServiceReferences(), ha)
        other = await self.fingerprint_with(ServiceReferences(
            references=(ServiceReference(
                "automation", "x", "automation.x", "$.action[0].action",
                MISSING_SERVICE, None),),
            documents={"automation": 9}, gaps={"service_reference_synthetic": 3},
        ), ha)
        self.assertEqual(none.fingerprint, empty.fingerprint)
        self.assertEqual(none.fingerprint, other.fingerprint)
        # The extraction really ran and differs, so the comparison is not vacuous.
        self.assertNotEqual(empty.service_references, other.service_references)

    async def test_the_fingerprint_function_takes_no_service_input(self):
        import inspect

        from ha_mcp_engineering.dependency.models import snapshot_fingerprint

        self.assertEqual(
            [], [name for name in inspect.signature(snapshot_fingerprint).parameters if "service" in name])

    async def test_a_service_edit_changes_the_fingerprint_only_through_the_configuration(self):
        # A changed literal service name edits the stored automation, which its
        # action profile already binds; the side field is not what moved it.
        first = await self.fingerprint_with(None, service_home(
            service_automation("synthetic_h579", {"action": PRESENT_SERVICE})))
        second = await self.fingerprint_with(None, service_home(
            service_automation("synthetic_h579", {"action": MISSING_SERVICE})))
        self.assertNotEqual(first.fingerprint, second.fingerprint)

if __name__ == "__main__" and "--generate" in sys.argv:
    import subprocess

    harness = Harness()
    asyncio.run(harness.asyncSetUp())
    try:
        values = asyncio.run(capture(harness))
    finally:
        asyncio.run(harness.asyncTearDown())
    commit = subprocess.run(
        ["git", "rev-parse", "HEAD"], cwd=ROOT, capture_output=True, text=True, check=True
    ).stdout.strip()
    GOLDEN.parent.mkdir(parents=True, exist_ok=True)
    GOLDEN.write_text(json.dumps({
        "provenance": {
            "generated_by": "python tests/test_hamcp579_service_names.py --generate",
            "note": "Written by the shipped dependency and integrity code before HAMCP-579 service names; do not edit by hand.",
            "source_commit": commit,
        },
        "values": values,
    }, indent=2, sort_keys=True) + "\n")
    print(f"wrote {GOLDEN} from {commit}")
    raise SystemExit(0)
