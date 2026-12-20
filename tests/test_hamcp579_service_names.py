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
from contextlib import ExitStack
import gc
import json
from pathlib import Path
import sys
import unittest
from unittest.mock import patch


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
        # HAMCP-845: the harness never runs as a test, so it has no asyncio
        # runner and its own doCleanups would drop every cleanup. Register
        # them on this test (the 189 pattern): the parent opened by its setUp
        # then ends in the context that opened it.
        self.harness.addCleanup = self.addCleanup
        self.harness.setUp()
        await self.harness.asyncSetUp()
        self.addAsyncCleanup(self.harness.asyncTearDown)

    async def test_identity_values_equal_those_written_by_the_tip_code(self):
        golden = json.loads(GOLDEN.read_text())
        self.assertRegex(golden["provenance"]["source_commit"], r"^[0-9a-f]{40}$")
        now = await capture(self.harness)
        expected = dict(golden["values"])
        default, default_now = expected.pop("default_query"), now.pop("default_query")
        # HAMCP-642: the dependency sources' provider id is part of the global
        # source fingerprint, and it moved from upstream_read_gateway to
        # mounted_configuration when the YAML reads went native, so the
        # three fingerprints folded from it differ from the tip's by design.
        # They bind a prepared page cursor (a stale one is refused), not a
        # stored approval; the approval-bound values below stay equal.
        folded = ("diagnostic_fingerprint", "evidence_fingerprint", "query_fingerprint")
        tip_types = expected["tip_types_query"]
        tip_types_now = now["tip_types_query"]
        for name in folded:
            self.assertRegex(tip_types_now.pop(name), r"^[0-9a-f]{64}$")
            tip_types.pop(name)
        for name in folded[:2]:
            self.assertRegex(default_now.pop(name), r"^[0-9a-f]{64}$")
            default.pop(name)
        self.assertEqual(expected, now)
        # The default query names every finding type, and a new type changes
        # that list, so only its query fingerprint may differ from the tip's;
        # every identity of the evidence it was built from is unchanged.
        self.assertNotEqual(default.pop("query_fingerprint"), default_now.pop("query_fingerprint"))
        default.pop("first_page_finding_ids")
        default_now.pop("first_page_finding_ids")
        self.assertEqual(default, default_now)



class HarnessCleanupTests(unittest.TestCase):
    """HAMCP-845: the hand-run harness's cleanups run, in the right context."""

    def test_the_harness_parent_ends_without_a_context_error(self):
        unraisable = []
        result = unittest.TestResult()
        with patch.object(sys, "unraisablehook", unraisable.append):
            outer = IdentityUnchangedTests("test_identity_values_equal_those_written_by_the_tip_code")
            outer.run(result)
            mount = outer.harness.mount
            left_behind = mount.exists()
            del outer
            gc.collect()
        self.assertEqual(result.errors + result.failures, [])
        self.assertEqual([type(item.exc_value).__name__ for item in unraisable], [])
        self.assertFalse(left_behind)
        self.assertFalse(mount.exists())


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

def template_section(*steps, key="action"):
    """A trigger-based template section whose action list calls ``steps``."""

    return {
        "trigger": [{"platform": "time", "at": "00:00:00"}],
        key: list(steps),
        "sensor": [{"name": "Synthetic action sensor", "unique_id": "synthetic_action_579",
                    "state": "{{ 1 }}"}],
    }


def found_in(reply, source_type):
    return sorted(
        (item["target_service"], item["source_id"])
        for item in missing_services(reply) if item["source_type"] == source_type
    )


class SourceTypeServiceTests(Harness):
    """Scripts (loaded and YAML) and templates: missing, present, dynamic."""

    async def reply(self, *, scripts=(), documents=None, **options):
        await self.setup_home(
            service_home(service_automation("synthetic_i579", {"action": PRESENT_SERVICE})),
            documents=documents or {}, **options)
        return await self.integrity()

    @staticmethod
    def ui(key, *steps):
        return script(key, sequence(*steps))

    async def test_script_missing_present_and_dynamic(self):
        await self.setup_home(service_home(
            service_automation("synthetic_j579", {"action": PRESENT_SERVICE}),
            scripts=[
                self.ui("synthetic_missing_579", {"action": MISSING_SERVICE}),
                self.ui("synthetic_present_579", {"action": PRESENT_SERVICE}),
                self.ui("synthetic_dynamic_579", {"action": TEMPLATED_SERVICE}),
            ]), documents={}, yaml_reader=False)
        reply = await self.integrity(source_types=["script"])
        self.assertEqual([(MISSING_SERVICE, "synthetic_missing_579")], found_in(reply, "script"))
        row = reply.data["service_name_check"]["sources"]["script"]
        self.assertEqual("checked", row["coverage"])
        self.assertEqual(2, row["literal_references"])
        self.assertEqual(1, row["not_checkable"]["dynamic"])
        self.assertIs(False, reply.data["service_name_check"]["dynamic_names_inferred"])

    async def test_yaml_script_missing_present_and_dynamic(self):
        reply = await self.reply(documents={"script": {
            "synthetic_ymissing_579": sequence({"action": MISSING_SERVICE}),
            "synthetic_ypresent_579": sequence({"action": PRESENT_SERVICE}),
            "synthetic_ydynamic_579": sequence({"action": TEMPLATED_SERVICE}),
        }}, script_reader=False)
        reply = await self.integrity(source_types=["script"])
        self.assertEqual([(MISSING_SERVICE, "synthetic_ymissing_579")], found_in(reply, "script"))
        row = reply.data["service_name_check"]["sources"]["script"]
        self.assertEqual(2, row["literal_references"])
        self.assertEqual(1, row["not_checkable"]["dynamic"])

    async def test_template_missing_present_and_dynamic(self):
        for name, step, expect_found, literal, dynamic in (
            ("missing", {"action": MISSING_SERVICE}, True, 1, 0),
            ("present", {"action": PRESENT_SERVICE}, False, 1, 0),
            ("dynamic", {"action": TEMPLATED_SERVICE}, False, 0, 1),
        ):
            with self.subTest(name=name):
                await self.reply(documents={"template": [template_section(step)]}, yaml_reader=True)
                reply = await self.integrity(source_types=["template"])
                self.assertEqual(
                    [MISSING_SERVICE] if expect_found else [],
                    [item[0] for item in found_in(reply, "template")])
                row = reply.data["service_name_check"]["sources"]["template"]
                self.assertEqual("checked", row["coverage"])
                self.assertEqual(literal, row["literal_references"])
                self.assertEqual(dynamic, row["not_checkable"]["dynamic"])

    async def test_a_template_with_the_actions_key_is_read_too(self):
        await self.reply(documents={"template": [
            template_section({"action": MISSING_SERVICE}, key="actions")]})
        reply = await self.integrity(source_types=["template"])
        self.assertEqual([MISSING_SERVICE], [item[0] for item in found_in(reply, "template")])

    async def test_a_template_without_actions_has_nothing_to_check(self):
        await self.reply(documents={"template": [
            {"sensor": [{"name": "Synthetic plain", "unique_id": "synthetic_plain_579",
                         "state": "{{ 1 }}"}]}]})
        reply = await self.integrity(source_types=["template"])
        self.assertEqual([], missing_services(reply))
        self.assertEqual(0, reply.data["service_name_check"]["sources"]["template"]["literal_references"])

    async def test_the_script_reader_is_authoritative_over_a_yaml_copy(self):
        await self.setup_home(service_home(
            service_automation("synthetic_k579", {"action": PRESENT_SERVICE}),
            scripts=[self.ui("synthetic_same_579", {"action": PRESENT_SERVICE})],
        ), documents={"script": {"synthetic_same_579": sequence({"action": MISSING_SERVICE})}})
        reply = await self.integrity(source_types=["script"])
        self.assertEqual([], missing_services(reply))
        self.assertEqual(1, reply.data["service_name_check"]["sources"]["script"]["literal_references"])


class WithdrawalServiceTests(Harness):
    """A withdrawn read withholds only the service names it supplied."""

    DOCUMENTS = {
        "script": {"synthetic_yaml_579": sequence({"action": "synthetic_domain_579.yaml_script"})},
        "template": [template_section({"action": "synthetic_domain_579.yaml_template"})],
    }

    async def prepare(self):
        await self.setup_home(service_home(
            service_automation("synthetic_l579", {"action": MISSING_SERVICE}),
            scripts=[script("synthetic_reader_579", sequence({"action": "synthetic_domain_579.reader_script"}))],
        ), documents=self.DOCUMENTS)

    async def services(self):
        reply = await self.integrity()
        return sorted(item["target_service"] for item in missing_services(reply))

    async def test_nothing_is_withdrawn_by_default(self):
        await self.prepare()
        self.assertEqual(
            sorted([MISSING_SERVICE, "synthetic_domain_579.reader_script",
                    "synthetic_domain_579.yaml_script", "synthetic_domain_579.yaml_template"]),
            await self.services())

    async def test_a_withdrawn_script_reader_withholds_only_its_names(self):
        await self.prepare()
        self.script_reader.active = False
        remaining = await self.services()
        self.assertNotIn("synthetic_domain_579.reader_script", remaining)
        self.assertIn(MISSING_SERVICE, remaining)
        self.assertIn("synthetic_domain_579.yaml_template", remaining)

    async def test_withdrawn_yaml_authority_withholds_yaml_names_but_not_the_reader_or_automation(self):
        await self.prepare()
        snapshot = self.index.snapshot
        from dataclasses import replace as replaced

        self.index.snapshot = replaced(snapshot, global_sources=replaced(
            snapshot.global_sources, yaml_authority_current=lambda: False))
        remaining = await self.services()
        self.assertEqual(
            sorted([MISSING_SERVICE, "synthetic_domain_579.reader_script"]), remaining)


class ShadowedScriptWithdrawalTests(Harness):
    """HAMCP579-R1-01: a YAML script the reader shadowed returns when the reader is withdrawn."""

    SAME = "synthetic_same_579"
    ONLY = "synthetic_yamlonly_579"
    SAME_SERVICE = "synthetic_domain_579.same_yaml"
    ONLY_SERVICE = "synthetic_domain_579.only_yaml"

    async def prepare(self):
        await self.setup_home(service_home(
            service_automation("synthetic_n579", {"action": PRESENT_SERVICE}),
            scripts=[script(self.SAME, sequence({"action": PRESENT_SERVICE}))],
        ), documents={"script": {
            self.SAME: sequence({"action": self.SAME_SERVICE}),
            self.ONLY: sequence({"action": self.ONLY_SERVICE}),
        }})

    async def test_the_yaml_copy_is_skipped_only_while_the_reader_is_current(self):
        await self.prepare()
        reply = await self.integrity(source_types=["script"])
        self.assertEqual([(self.ONLY_SERVICE, self.ONLY)], found_in(reply, "script"))
        row = reply.data["service_name_check"]["sources"]["script"]
        self.assertEqual((2, 2), (row["documents_examined"], row["literal_references"]))
        self.script_reader.active = False
        reply = await self.integrity(source_types=["script"])
        self.assertEqual(
            sorted([(self.SAME_SERVICE, self.SAME), (self.ONLY_SERVICE, self.ONLY)]),
            found_in(reply, "script"))
        row = reply.data["service_name_check"]["sources"]["script"]
        self.assertEqual((2, 2), (row["documents_examined"], row["literal_references"]))


class CapServiceTests(Harness):
    """HAMCP579-R1-02: every origin counts against the cap, and a drop is named."""

    CAP = 2

    def capped(self):
        from ha_mcp_engineering.dependency import provider, script_sources, yaml_sources

        stack = ExitStack()
        for module in (provider, script_sources, yaml_sources):
            stack.enter_context(patch.object(module, "MAX_SERVICE_REFERENCES", self.CAP))
        self.addCleanup(stack.close)

    def assert_named(self, reply, source_type):
        check = reply.data["service_name_check"]
        self.assertGreater(check["bounded"].get("service_reference_limit_exceeded", 0), 0)
        self.assertEqual("bounded", check["sources"][source_type]["coverage"])
        self.assertLessEqual(len(self.index.snapshot.service_references.references), self.CAP)

    async def test_three_one_call_scripts_store_at_most_the_cap_and_name_the_drop(self):
        # The automation has no service call, so only the script collector's own
        # slice drops a call: the merge sees exactly the cap.
        self.capped()
        await self.setup_home(service_home(
            service_automation("synthetic_o579", {"delay": "00:00:01"}),
            scripts=[script(f"synthetic_cap_{name}_579", sequence({"action": f"synthetic_domain_579.{name}"}))
                     for name in ("one", "two", "three")],
        ), documents={}, yaml_reader=False)
        reply = await self.integrity(source_types=["script"])
        self.assert_named(reply, "script")
        self.assertEqual(1, reply.data["service_name_check"]["bounded"]["service_reference_limit_exceeded"])
        self.assertLessEqual(len(missing_services(reply)), self.CAP)

    async def test_three_one_call_yaml_scripts_store_at_most_the_cap_and_name_the_drop(self):
        self.capped()
        await self.setup_home(service_home(
            service_automation("synthetic_o2_579", {"delay": "00:00:01"}),
        ), documents={"script": {
            f"synthetic_ycap_{name}_579": sequence({"action": f"synthetic_domain_579.y{name}"})
            for name in ("one", "two", "three")
        }}, script_reader=False)
        reply = await self.integrity(source_types=["script"])
        self.assert_named(reply, "script")
        self.assertEqual(1, reply.data["service_name_check"]["bounded"]["service_reference_limit_exceeded"])
        self.assertLessEqual(len(missing_services(reply)), self.CAP)

    async def test_five_automation_calls_store_the_cap_and_name_the_drop(self):
        self.capped()
        await self.setup_home(service_home(
            service_automation(
                "synthetic_p579", *({"action": f"synthetic_domain_579.step{i}"} for i in range(5))),
            service_automation("synthetic_q579", {"action": MISSING_SERVICE}),
        ))
        reply = await self.integrity(source_types=["automation"])
        self.assert_named(reply, "automation")
        # Six automation calls, two kept; the harness's own scripts add to the count.
        self.assertGreaterEqual(
            reply.data["service_name_check"]["bounded"]["service_reference_limit_exceeded"], 4)
        self.assertEqual(
            self.CAP,
            len([item for item in self.index.snapshot.service_references.references
                 if item.origin == "automation"]))

    async def test_an_unbounded_source_is_still_reported_checked(self):
        await self.setup_home(service_home(service_automation("synthetic_r579", {"action": MISSING_SERVICE})))
        reply = await self.integrity(source_types=["automation"])
        check = reply.data["service_name_check"]
        self.assertEqual("checked", check["sources"]["automation"]["coverage"])
        self.assertNotIn("service_reference_limit_exceeded", check["bounded"])


class UnusableServiceListTests(Harness):
    """HAMCP579-R1-03: a service list that cannot be trusted whole yields no finding."""

    async def reply_with(self, body, *, limit=None):
        await self.setup_home(service_home(service_automation("synthetic_s579", {"action": MISSING_SERVICE})))
        inner = self.rest.request

        async def request(method, path, *args, **kwargs):
            if method == "GET" and str(path) == "/services":
                return body() if callable(body) else body
            return await inner(method, path, *args, **kwargs)

        self.rest.request = request
        if limit is None:
            return await self.integrity(source_types=["automation"])
        from ha_mcp_engineering.integrity import provider

        with patch.object(provider, limit[0], limit[1]):
            return await self.integrity(source_types=["automation"])

    def assert_unusable(self, reply):
        self.assertEqual([], missing_services(reply))
        self.assertEqual("unavailable", reply.data["service_name_check"]["service_list"])

    async def test_a_list_over_the_name_bound_is_unavailable_not_partial(self):
        # The missing name is not in the first names read; a partial set would report it.
        self.assert_unusable(await self.reply_with(
            [{"domain": "synthetic_domain_579", "services": {f"s{i}": {} for i in range(3)}}],
            limit=("MAX_SERVICE_NAMES", 1)))

    async def test_a_list_over_the_domain_bound_is_unavailable(self):
        self.assert_unusable(await self.reply_with(
            [{"domain": f"d{i}", "services": {}} for i in range(3)],
            limit=("MAX_SERVICE_LIST_DOMAINS", 2)))

    async def test_a_body_that_is_not_a_list_is_unavailable(self):
        self.assert_unusable(await self.reply_with({"domain": "light", "services": {}}))

    async def test_a_row_that_is_not_a_mapping_is_unavailable(self):
        self.assert_unusable(await self.reply_with(
            [{"domain": "light", "services": {"turn_on": {}}}, "synthetic_bad_row"]))

    async def test_a_row_with_a_bad_domain_or_services_is_unavailable(self):
        for row in ({"domain": 7, "services": {}}, {"domain": "light", "services": []},
                    {"domain": "light", "services": {3: {}}}):
            with self.subTest(row=row):
                self.assert_unusable(await self.reply_with([row]))

    async def test_a_usable_small_list_still_reports_the_missing_service(self):
        reply = await self.reply_with([{"domain": "light", "services": {"turn_on": {}}}])
        self.assertEqual([MISSING_SERVICE], [item["target_service"] for item in missing_services(reply)])


class SchemaTests(unittest.TestCase):
    def test_the_tool_schema_finding_types_equal_the_integrity_finding_types(self):
        from ha_mcp_engineering.integrity.models import FINDING_TYPES
        from ha_mcp_engineering.tools import get_registered_server, registered_tools

        schema = registered_tools(get_registered_server())["configuration_integrity_analysis"].parameters
        listed = schema["properties"]["finding_types"]
        enum = (listed.get("items") or {}).get("enum")
        if enum is None:
            enum = next(
                branch["items"]["enum"] for branch in listed.get("anyOf", [])
                if isinstance(branch.get("items"), dict) and "enum" in branch["items"])
        self.assertEqual(list(FINDING_TYPES), list(enum))
        self.assertIn("missing_service_reference", enum)


class ExtractorTests(unittest.TestCase):
    """The pure extractor, without a home: containers, skips, bounds."""

    @staticmethod
    def extract(config, source_type="script"):
        from ha_mcp_engineering.dependency.extraction import extract_service_references

        return extract_service_references(
            config, source_type=source_type, source_id="synthetic_x579", source_entity_id=None)

    def names(self, config, source_type="script"):
        refs, _ = self.extract(config, source_type)
        return [(item.config_path, item.service, item.reason) for item in refs]

    def test_every_container_is_walked_with_its_path(self):
        found = self.names({"sequence": [
            {"if": [], "then": [{"action": "a_d.then"}], "else": [{"action": "a_d.otherwise"}]},
            {"parallel": [{"action": "a_d.parallel"}, {"sequence": [{"action": "a_d.nested"}]}]},
            {"choose": [{"conditions": [], "sequence": [{"action": "a_d.option"}]}],
             "default": [{"action": "a_d.default"}]},
            {"repeat": {"while": [], "sequence": [{"action": "a_d.repeat"}]}},
        ]})
        self.assertEqual(
            sorted(["a_d.then", "a_d.otherwise", "a_d.parallel", "a_d.nested", "a_d.option",
                    "a_d.default", "a_d.repeat"]),
            sorted(item[1] for item in found))
        self.assertIn("$.sequence[0].then[0].action", [item[0] for item in found])

    def test_a_single_action_mapping_is_read(self):
        self.assertEqual(
            [("$.action.action", "a_d.only", None)],
            self.names({"action": {"action": "a_d.only"}}, "template"))

    def test_the_root_key_depends_on_the_source_type(self):
        self.assertEqual([], self.names({"action": [{"action": "a_d.x"}]}, "script"))
        self.assertEqual([], self.names({"sequence": [{"action": "a_d.x"}]}, "automation"))
        self.assertEqual([], self.names({"sequence": [{"action": "a_d.x"}]}, "template"))
        self.assertEqual([], self.names({"action": [{"action": "a_d.x"}]}, "unknown"))

    def test_a_blueprint_script_without_a_sequence_has_nothing_to_walk(self):
        self.assertEqual(([], {}), self.extract({"use_blueprint": {"path": "synthetic.yaml"}}))

    def test_two_roots_are_ambiguous_and_nothing_is_guessed(self):
        refs, gaps = self.extract(
            {"action": [{"action": "a_d.x"}], "actions": [{"action": "a_d.y"}]}, "automation")
        self.assertEqual([], refs)
        self.assertEqual({"service_reference_root_ambiguous": 1}, gaps)

    def test_a_disabled_step_is_skipped_but_an_unresolvable_enabled_flag_is_a_gap(self):
        refs, gaps = self.extract({"sequence": [
            {"action": "a_d.off", "enabled": False},
            {"action": "a_d.unknown", "enabled": "{{ x }}"},
            {"action": "a_d.on", "enabled": True},
        ]})
        self.assertEqual(["a_d.on"], [item.service for item in refs])
        self.assertEqual({"service_reference_enabled_unresolved": 1}, gaps)

    def test_a_non_mapping_step_is_a_gap_not_a_name(self):
        refs, gaps = self.extract({"sequence": ["a_d.bare", 3]})
        self.assertEqual([], refs)
        self.assertEqual({"service_reference_action_invalid": 2}, gaps)

    def test_a_service_template_key_and_every_template_marker_are_dynamic(self):
        found = self.names({"sequence": [
            {"service_template": "a_d.x"}, {"action": "{{ a }}.x"}, {"action": "a_d.{% if 1 %}x{% endif %}"},
            {"action": "{# c #}a_d.x"}, {"action": 5}, {"action": None},
        ]})
        self.assertEqual({"dynamic"}, {item[2] for item in found})
        self.assertEqual(6, len(found))

    def test_a_name_must_be_a_lowercase_ascii_domain_service(self):
        for value in ("A_d.x", "a_d", "a_d.x.y", "a d.x", ".x", "a_d.", "a_d.x\n", "ä_d.x", "x" * 65 + ".y"):
            with self.subTest(value=value):
                found = self.names({"sequence": [{"action": value}]})
                self.assertEqual([("$.sequence[0].action", None, "malformed")], found)

    def test_a_step_with_two_name_keys_is_ambiguous(self):
        found = self.names({"sequence": [{"action": "a_d.x", "service_template": "a_d.y"}]})
        self.assertEqual([("$.sequence[0]", None, "ambiguous")], found)

    def test_data_target_and_conditions_are_never_entered(self):
        self.assertEqual([("$.sequence[0].action", "a_d.call", None)], self.names({"sequence": [{
            "action": "a_d.call",
            "data": {"action": "a_d.in_data", "sequence": [{"action": "a_d.in_data_sequence"}]},
            "target": {"action": "a_d.in_target"},
            "conditions": [{"action": "a_d.in_conditions"}],
        }]}))

    def test_the_reference_bound_is_enforced_and_named(self):
        from ha_mcp_engineering.dependency import extraction

        with patch.object(extraction, "MAX_SERVICE_REFERENCES", 2):
            refs, gaps = self.extract({"sequence": [{"action": "a_d.x"}] * 5})
        self.assertEqual(2, len(refs))
        self.assertEqual(3, gaps["service_reference_limit_exceeded"])

    def test_the_node_and_depth_bounds_stop_the_walk_and_are_named(self):
        from ha_mcp_engineering.dependency import extraction

        with patch.object(extraction, "MAX_SERVICE_ACTION_NODES", 3):
            _, gaps = self.extract({"sequence": [{"action": "a_d.x"}] * 10})
        self.assertIn("service_reference_nodes_exceeded", gaps)
        deep = {"action": "a_d.deep"}
        for _ in range(extraction.MAX_SERVICE_ACTION_DEPTH + 2):
            deep = {"sequence": [deep]}
        refs, gaps = self.extract({"sequence": [deep]})
        self.assertEqual([], refs)
        self.assertIn("service_reference_depth_exceeded", gaps)

    def test_a_malformed_container_is_a_gap(self):
        _, gaps = self.extract({"sequence": [{"choose": "x", "repeat": 3}]})
        self.assertEqual({"service_reference_action_invalid": 2}, gaps)


class MergeTests(unittest.TestCase):
    """The side field the index stores: origins, failed reads, the total cap."""

    @staticmethod
    def refs(source_type, *services, source_id="synthetic_m579"):
        from ha_mcp_engineering.dependency.models import ServiceReference

        return tuple(
            ServiceReference(source_type, source_id, None, f"$.x[{i}]", name, None)
            for i, name in enumerate(services))

    def merged(self, *, automation=(), reader=None, reader_ids=(), yaml=None):
        from types import SimpleNamespace

        from ha_mcp_engineering.dependency.models import ServiceReferences
        from ha_mcp_engineering.dependency.provider import _merged_service_references

        script_diagnostics = None if reader is None else SimpleNamespace(
            service_references=ServiceReferences(reader, {"script": len(reader)}, {}),
            source_providers=tuple((item, "reader") for item in reader_ids))
        yaml_sources = None if yaml is None else SimpleNamespace(
            service_references=ServiceReferences(yaml["refs"], {"template": 1, "script": 1}, {}),
            template_coverage=SimpleNamespace(completeness=yaml.get("template", "complete")),
            script_coverage=SimpleNamespace(completeness=yaml.get("script", "complete")),
            script_ids=tuple(yaml.get("script_ids", ())))
        return _merged_service_references(
            ServiceReferences(automation, {"automation": 1}, {}), script_diagnostics, yaml_sources)

    def test_each_reference_keeps_the_read_that_supplied_it(self):
        merged = self.merged(
            automation=self.refs("automation", "a_d.a"),
            reader=self.refs("script", "a_d.r"),
            yaml={"refs": self.refs("script", "a_d.y", source_id="synthetic_y579")
                  + self.refs("template", "a_d.t"), "script_ids": ["synthetic_y579"]})
        self.assertEqual(
            {("a_d.a", "automation"), ("a_d.r", "script_reader"),
             ("a_d.y", "yaml"), ("a_d.t", "yaml")},
            {(item.service, item.origin) for item in merged.references})

    def test_a_shadowed_yaml_script_is_kept_and_counted_for_the_query_to_skip(self):
        # The reader's authority is judged at query time, so a YAML copy of the
        # same id survives the build and is counted as shadowed (HAMCP579-R1-01).
        merged = self.merged(
            reader=self.refs("script", "a_d.reader", source_id="synthetic_same579"),
            reader_ids=["synthetic_same579"],
            yaml={"refs": self.refs("script", "a_d.yaml", source_id="synthetic_same579"),
                  "script_ids": ["synthetic_same579", "synthetic_only579"]})
        self.assertEqual(
            {("a_d.reader", "script_reader"), ("a_d.yaml", "yaml")},
            {(item.service, item.origin) for item in merged.references})
        self.assertEqual((2, 1), (merged.documents["yaml_script"], merged.documents["yaml_script_shadowed"]))

    def test_a_failed_yaml_read_contributes_no_names_and_no_documents(self):
        merged = self.merged(yaml={
            "refs": self.refs("script", "a_d.y") + self.refs("template", "a_d.t"),
            "template": "unavailable", "script": "unavailable", "script_ids": ["synthetic_m579"]})
        self.assertEqual([], list(merged.references))
        self.assertEqual((0, 0), (merged.documents["yaml_template"], merged.documents["yaml_script"]))

    def test_one_failed_yaml_source_leaves_the_other(self):
        merged = self.merged(yaml={
            "refs": self.refs("script", "a_d.y") + self.refs("template", "a_d.t"),
            "template": "unavailable", "script_ids": ["synthetic_m579"]})
        self.assertEqual(["a_d.y"], [item.service for item in merged.references])

    def test_the_total_is_capped_and_named(self):
        from ha_mcp_engineering.dependency import provider

        with patch.object(provider, "MAX_SERVICE_REFERENCES", 3):
            merged = self.merged(
                automation=self.refs("automation", "a_d.1", "a_d.2"),
                reader=self.refs("script", "a_d.3", "a_d.4", "a_d.5"))
        self.assertEqual(3, len(merged.references))
        self.assertEqual(2, merged.gaps["service_reference_limit_exceeded"])

    def test_automation_references_alone_are_capped_and_named(self):
        from ha_mcp_engineering.dependency import provider

        with patch.object(provider, "MAX_SERVICE_REFERENCES", 2):
            merged = self.merged(automation=self.refs("automation", "a_d.1", "a_d.2", "a_d.3", "a_d.4", "a_d.5"))
        self.assertEqual(2, len(merged.references))
        self.assertEqual(3, merged.gaps["service_reference_limit_exceeded"])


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
