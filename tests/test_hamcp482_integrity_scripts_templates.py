"""HAMCP-482: configuration_integrity_analysis consumes scripts and templates.

Design r2 (D1-FF, D2-C, D3-C, D4-FF stored objects only, D5-FF, D6-C). These
tests build the real dependency index with the HAMCP-212 script reader and the
HAMCP-264 YAML reader route of ``UpstreamReadGateway`` over a synthetic
transport, then run the real integrity service. They prove:

* loaded, stored and YAML-only scripts are consumed once each, with the
  ``entity_dependency_analysis`` call precedence, inside their own budgets;
  automation call edges and the scene, group and dashboard partition are not
  displaced by script volume;
* a script's or template's entity state never sets a finding's severity, and
  an automation's call to a script carries the automation's own state;
* withdrawn script authority removes loaded script evidence; the row stays
  ``partial`` while YAML-only scripts were read, even with no entity
  reference, and is ``failed`` otherwise, and is never ``unavailable``;
* incompletely read script and template sources qualify orphan candidates;
* a cursor and the commit check refuse when only the script evidence changed;
* script dynamics have their own cap; YAML dynamics stay a count gap;
* the reply keeps its schema, and no options flow is opened.

Every value is synthetic. No live dependency is used.
"""

from __future__ import annotations

from dataclasses import replace
import json
from pathlib import Path
import sys
import unittest
from unittest.mock import patch


ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "hass_mcp_engineering_beta"), str(ROOT / "tests"), str(ROOT)]

from ha_mcp_engineering.dependency.index import DependencyIndex  # noqa: E402
from ha_mcp_engineering.dependency.provider import DirectHaDependencyProvider  # noqa: E402
from ha_mcp_engineering.errors import ErrorCode, GovernanceError  # noqa: E402
from ha_mcp_engineering.integrity import provider as integrity_provider  # noqa: E402
from ha_mcp_engineering.integrity.provider import DirectHaIntegrityProvider  # noqa: E402
from ha_mcp_engineering.integrity.service import ConfigurationIntegrityAnalysisService  # noqa: E402
from ha_mcp_engineering.observability import METRICS  # noqa: E402
from tests.hamcp209_fixtures import read_blueprint, record  # noqa: E402
from tests.hamcp212_fixtures import SyntheticScriptReader, script  # noqa: E402
from tests.test_hamcp209_fast_dependency_index import _AnalysisRest  # noqa: E402
from tests.test_hamcp227_global_sources import (  # noqa: E402
    ALL_SOURCES,
    BLUEPRINT_READER,
    SECRET,
    CountingWebSocket,
    Home,
    registry_row,
)
from tests.test_hamcp264_yaml_dependency_sources import YamlGatewayCase  # noqa: E402


MISSING_UI = "light.synthetic_missing_ui_script"
MISSING_YAML = "light.synthetic_missing_yaml_script"
MISSING_TEMPLATE = "sensor.synthetic_missing_template_source"
MISSING_SCENE = "light.synthetic_missing_scene_member"
MISSING_CALLED = "script.synthetic_missing_called"
MISSING_AUTOMATION = "light.synthetic_missing_automation_target"
ORPHAN = "light.synthetic_registry_orphan"
SCRIPT_ONLY_REGISTRY = "light.synthetic_registry_script_only"
DYNAMIC_TEMPLATE = "{{ is_state(states('input_text.synthetic_target'), 'on') }}"

BROKEN_SCENE = {"entity_id": "scene.synthetic_broken_482", "state": "2026-01-01T00:00:00+00:00",
                "attributes": {"friendly_name": "Synthetic broken", "entity_id": [MISSING_SCENE]}}


def sequence(*steps):
    return {"alias": "Synthetic script", "sequence": list(steps)}


def turn_on(entity_id):
    return {"action": "light.turn_on", "target": {"entity_id": entity_id}}


def call(entity_id, key="action"):
    return {key: "script.turn_on", "target": {"entity_id": entity_id}}


def template_condition(template=DYNAMIC_TEMPLATE):
    return {"condition": "template", "value_template": template}


TEMPLATE_YAML = [
    {"sensor": [{"name": "Synthetic template gap", "unique_id": "synthetic_template_gap",
                 "state": "{{ states('" + MISSING_TEMPLATE + "') }}"}]},
    {"sensor": [{"name": "Synthetic template dynamic", "unique_id": "synthetic_template_dynamic",
                 "state": "{{ states(states('input_text.synthetic_target')) }}"}]},
]
YAML_SCRIPTS = {
    "synthetic_yaml_gap": sequence(turn_on(MISSING_YAML)),
    # Also loaded below: the loaded or stored read is authoritative for it.
    "synthetic_ui_gap": sequence(turn_on(MISSING_UI)),
}
DOCUMENTS = {"template": TEMPLATE_YAML, "script": YAML_SCRIPTS}
NO_SCRIPT_DOCUMENTS = {"template": TEMPLATE_YAML}
# Cursor r1 HAMCP482-R1-02: a YAML script read with no entity reference.
DEVICE_ONLY_DOCUMENTS = {"template": TEMPLATE_YAML, "script": {
    "synthetic_device_only": sequence({"action": "light.turn_on",
                                       "target": {"device_id": "synthetic_device_482"}}),
}}


def ui_scripts(state="off"):
    return [
        script("synthetic_ui_gap", sequence(turn_on(MISSING_UI)), state=state),
        script("synthetic_ui_caller", sequence(call(MISSING_CALLED))),
        script("synthetic_ui_dynamic", sequence(template_condition())),
        script("synthetic_ui_registry", sequence(turn_on(SCRIPT_ONLY_REGISTRY))),
    ]


def automations():
    return [
        record("automation.synthetic_caller_482", {
            "id": "synthetic_caller_482", "alias": "Synthetic caller",
            "trigger": [{"platform": "state", "entity_id": "binary_sensor.synthetic_door"}],
            "action": [call(MISSING_CALLED, "service"), {"service": "light.turn_on",
                                                     "target": {"entity_id": MISSING_AUTOMATION}}],
        }),
        record("automation.synthetic_dynamic_482", {
            "id": "synthetic_dynamic_482", "alias": "Synthetic dynamic",
            "trigger": [{"platform": "state", "entity_id": "binary_sensor.synthetic_door"}],
            "condition": [template_condition()],
            "action": [{"service": "light.turn_on", "target": {"entity_id": "light.synthetic_kitchen"}}],
        }),
    ]


def home(*, scripts=None, scenes=True):
    ha = Home(scenes=False, extra_states=[BROKEN_SCENE] if scenes else [],
              extra_registry=[registry_row(ORPHAN), registry_row(SCRIPT_ONLY_REGISTRY)])
    ha.scripts = {item["entity_id"]: item for item in (ui_scripts() if scripts is None else scripts)}
    ha.automations = {item["entity_id"]: item for item in automations()}
    return ha


class RecordingRest(_AnalysisRest):
    def __init__(self, ha):
        super().__init__(ha)
        self.sent: list[tuple[str, str]] = []

    async def request(self, method, path, *args, **kwargs):
        self.sent.append((method, str(path)))
        return await super().request(method, path, *args, **kwargs)


class RecordingWebSocket(CountingWebSocket):
    def __init__(self, ha):
        super().__init__(ha)
        self.sent: list[str] = []

    async def command(self, payload):
        self.sent.append(str(payload.get("type")))
        return await super().command(payload)


def rows(data) -> dict:
    return {item["source_type"]: item for item in data["source_coverage_matrix"]}


def of(data, source_type, finding_type=None):
    return [item for item in data["findings"] if item.get("source_type") == source_type
            and (finding_type is None or item["finding_type"] == finding_type)]


def targets(data, source_type):
    return sorted(item.get("target_entity_id") for item in of(data, source_type, "missing_entity_reference"))


def bounded(data, reason):
    return [item for item in data["bounded_sources"] if item.get("reason_code") == reason]


class Harness(YamlGatewayCase):
    """The real index, YAML reader route, script reader and integrity service."""

    async def asyncSetUp(self):
        METRICS.reset()
        self.blueprints = patch(BLUEPRINT_READER, side_effect=read_blueprint)
        self.blueprints.start()

    async def asyncTearDown(self):
        self.blueprints.stop()
        METRICS.reset()

    async def setup_home(self, ha=None, *, documents=DOCUMENTS, script_reader=True, yaml_reader=True):
        self.ha = ha if ha is not None else home()
        self.script_reader = SyntheticScriptReader(self.ha)
        factory = await self.gateway_reader(documents) if yaml_reader else None
        self.rest, self.websocket = RecordingRest(self.ha), RecordingWebSocket(self.ha)
        self.index = DependencyIndex(DirectHaDependencyProvider(
            self.rest, self.websocket, secret=SECRET, yaml_reader_factory=factory,
            script_reader_factory=(lambda: self.script_reader) if script_reader else None,
        ))
        await self.index.get(refresh=True)
        self.provider = DirectHaIntegrityProvider(
            self.index, self.rest, self.websocket, secret=SECRET, ha_token=SECRET)
        self.service = ConfigurationIntegrityAnalysisService(self.provider)

    async def integrity(self, **kwargs):
        values = {"source_types": ALL_SOURCES, "detail_level": "evidence", "limit": 100}
        return await self.service.analyze(**{**values, **kwargs})

    def replace_scripts(self, **changes):
        snapshot = self.index.snapshot
        self.index.snapshot = replace(
            snapshot, script_diagnostics=replace(snapshot.script_diagnostics, **changes))


class ScriptIntakeTests(Harness):
    maxDiff = None

    async def test_each_script_is_classified_exactly_once(self):
        await self.setup_home()
        data = (await self.integrity()).data
        found = [(item["source_id"], item["target_entity_id"]) for item in of(data, "script")
                 if item["finding_type"] == "missing_entity_reference"]
        # The loaded copy of a script also in YAML is the only copy; the
        # YAML-only script is added once; the call is reported once.
        self.assertEqual(sorted(found), [
            ("synthetic_ui_caller", MISSING_CALLED),
            ("synthetic_ui_gap", MISSING_UI),
            ("synthetic_yaml_gap", MISSING_YAML),
        ])
        self.assertEqual(len({item["finding_id"] for item in data["findings"]}), len(data["findings"]))
        matrix = rows(data)
        self.assertEqual(matrix["script"]["completeness"], "partial")
        self.assertEqual(matrix["script"]["provider"], "direct_ha_api+mounted_configuration")

    async def test_scene_group_and_dashboard_counts_do_not_move_with_scripts(self):
        await self.setup_home(script_reader=False, documents=NO_SCRIPT_DOCUMENTS)
        before = (await self.integrity()).data
        await self.setup_home()
        after = (await self.integrity()).data
        self.assertTrue(of(before, "scene"))
        for source_type in ("scene", "group", "dashboard", "template"):
            self.assertEqual(of(after, source_type), of(before, source_type), source_type)
        # The automation's script call now cites the call evidence; nothing
        # else about it changes.
        self.assertEqual(*[[{key: value for key, value in item.items() if key != "evidence_references"}
                            for item in of(data, "automation")] for data in (after, before)])
        self.assertFalse(of(before, "script"))
        self.assertTrue(of(after, "script"))

    async def test_an_automation_call_edge_does_not_use_the_script_budget(self):
        await self.setup_home()
        with patch.object(integrity_provider, "MAX_SCRIPT_REFERENCES", 0):
            data = (await self.integrity()).data
        self.assertFalse(of(data, "script", "missing_entity_reference"))
        calls = [item for item in of(data, "automation") if item.get("target_entity_id") == MISSING_CALLED]
        self.assertEqual([item["configuration_paths"] for item in calls], [["$.action[0].target.entity_id"]])
        self.assertIn(MISSING_AUTOMATION, targets(data, "automation"))

    async def test_a_replacing_call_keeps_the_automation_severity(self):
        await self.setup_home()
        data = (await self.integrity()).data
        [found] = [item for item in of(data, "automation") if item.get("target_entity_id") == MISSING_CALLED]
        self.assertEqual((found["severity"], found["source_enabled"]), ("high", True))
        self.assertEqual(found["source_name"], "automation.synthetic_caller_482")
        call = [item for item in self.index.snapshot.script_diagnostics.visible().call_findings
                if item.source_type == "automation"]
        self.assertEqual(found["evidence_references"], [item.evidence_id for item in call])

    async def test_a_script_call_is_kept_ahead_of_the_script_budget(self):
        await self.setup_home()
        with patch.object(integrity_provider, "MAX_SCRIPT_REFERENCES", 1):
            data = (await self.integrity()).data
        self.assertEqual(targets(data, "script"), [MISSING_CALLED])
        self.assertEqual(rows(data)["script"]["completeness"], "partial")

    async def test_script_overflow_is_partial_and_named_in_bounded_sources(self):
        self.assertEqual(integrity_provider.MAX_SCRIPT_REFERENCES, 10_000)
        await self.setup_home()
        with patch.object(integrity_provider, "MAX_SCRIPT_REFERENCES", 2):
            output = await self.integrity()
        data = output.data
        matrix = rows(data)
        self.assertTrue(output.partial)
        self.assertEqual(matrix["script"]["completeness"], "partial")
        dropped = [item for item in matrix["script"]["warnings"]
                   if item.startswith("integrity_script_reference_limit:")]
        self.assertEqual(len(dropped), 1)
        count = int(dropped[0].split(":")[1])
        self.assertGreater(count, 0)
        entries = bounded(data, "integrity_script_reference_limit")
        self.assertEqual(len(entries), count)
        for entry in entries:
            self.assertEqual(entry["source_type"], "script")
            self.assertEqual((entry["bound"], entry["bound_value"]), ("MAX_SCRIPT_REFERENCES", 2))
        # Service-name findings (HAMCP-579) are not entity references and sit outside this budget.
        self.assertEqual(len(of(data, "script")) - len(of(data, "script", "unresolved_dynamic_reference"))
                         - len(of(data, "script", "missing_service_reference")), 2)


    async def test_script_dynamics_have_their_own_budget(self):
        self.assertEqual(integrity_provider.MAX_SCRIPT_DYNAMIC_REFERENCES, 1_000)
        await self.setup_home()
        with patch.object(integrity_provider, "MAX_SCRIPT_DYNAMIC_REFERENCES", 0):
            data = (await self.integrity()).data
        self.assertFalse(of(data, "script", "unresolved_dynamic_reference"))
        self.assertEqual(len(of(data, "automation", "unresolved_dynamic_reference")), 1)
        self.assertIn("integrity_script_dynamic_reference_limit: 1", rows(data)["script"]["warnings"])
        [entry] = bounded(data, "integrity_script_dynamic_reference_limit")
        self.assertEqual((entry["source_type"], entry["bound"], entry["bound_value"]),
                         ("script", "MAX_SCRIPT_DYNAMIC_REFERENCES", 0))

    async def test_a_template_in_a_script_condition_is_one_target_free_dynamic(self):
        await self.setup_home()
        data = (await self.integrity()).data
        [dynamic] = of(data, "script", "unresolved_dynamic_reference")
        self.assertEqual(dynamic["source_id"], "synthetic_ui_dynamic")
        self.assertIsNone(dynamic.get("target_entity_id"))
        self.assertNotIn("source_enabled", dynamic)


def planted(item, name, **changes):
    """A synthetic copy of ``item`` with its own identity."""
    return replace(item, source_id=f"synthetic_{name}", evidence_id=f"ev_synthetic_{name}", **changes)


class ScriptFamilyTests(Harness):
    """The script family's order, precedence, deduplication, cap and scope."""

    async def setup_family(self, *, findings=(), calls=(), dynamics=None):
        await self.setup_home(documents=NO_SCRIPT_DOCUMENTS)
        visible = self.index.snapshot.script_diagnostics.visible()
        [self.finding] = [item for item in visible.findings if item.target_entity_id == MISSING_UI]
        [self.call] = [item for item in visible.call_findings if item.source_type == "script"]
        self.dynamics = visible.dynamic_references
        changes = {"findings": tuple(findings(self) if callable(findings) else findings),
                   "call_findings": tuple(calls(self) if callable(calls) else calls)}
        if dynamics is not None:
            changes["dynamic_references"] = tuple(dynamics(self))
        self.replace_scripts(**changes)

    def target(self, name):
        return f"light.synthetic_missing_{name}"

    def gap(self, name, **changes):
        return planted(self.finding, name, target_entity_id=self.target(name), **changes)

    def script_call(self, name):
        return planted(self.call, name)

    def limit(self, data):
        return [item for item in rows(data)["script"]["warnings"]
                if item.startswith("integrity_script_reference_limit:")]

    async def test_the_lowest_script_call_is_kept_first(self):
        await self.setup_family(calls=lambda case: (case.script_call("call_b"), case.script_call("call_a")),
                                findings=lambda case: (case.gap("aa_gap"),))
        with patch.object(integrity_provider, "MAX_SCRIPT_REFERENCES", 1):
            data = (await self.integrity()).data
        self.assertEqual([item["source_id"] for item in of(data, "script", "missing_entity_reference")],
                         ["synthetic_call_a"])
        self.assertEqual(sorted(item["source_id"] for item in bounded(data, "integrity_script_reference_limit")),
                         ["synthetic_aa_gap", "synthetic_call_b"])

    async def test_a_script_call_replaces_a_copy_at_its_path(self):
        await self.setup_family(calls=lambda case: (case.call,),
                                findings=lambda case: (replace(case.call, evidence_id="ev_synthetic_copy"),))
        data = (await self.integrity()).data
        [found] = of(data, "script", "missing_entity_reference")
        self.assertEqual(found["evidence_references"], [self.call.evidence_id])
        self.assertFalse(self.limit(data))

    async def test_a_repeated_evidence_id_is_admitted_once(self):
        await self.setup_family(findings=lambda case: (case.gap("a"), case.gap("a"), case.gap("b")))
        with patch.object(integrity_provider, "MAX_SCRIPT_REFERENCES", 2):
            data = (await self.integrity()).data
        self.assertEqual(targets(data, "script"), [self.target("a"), self.target("b")])
        self.assertFalse(self.limit(data))
        self.assertFalse(bounded(data, "integrity_script_reference_limit"))

    async def test_one_over_the_cap_drops_exactly_one(self):
        await self.setup_family(findings=lambda case: (case.gap("a"), case.gap("b"), case.gap("c")))
        with patch.object(integrity_provider, "MAX_SCRIPT_REFERENCES", 2):
            data = (await self.integrity()).data
        self.assertEqual(targets(data, "script"), [self.target("a"), self.target("b")])
        self.assertEqual(self.limit(data), ["integrity_script_reference_limit: 1"])
        [entry] = bounded(data, "integrity_script_reference_limit")
        self.assertEqual(entry["source_id"], "synthetic_c")

    async def test_a_script_finding_state_is_cleared(self):
        await self.setup_family(findings=lambda case: (case.gap("on", source_state="on"),))
        data = (await self.integrity()).data
        [found] = of(data, "script", "missing_entity_reference")
        self.assertEqual(found["severity"], "medium")
        self.assertNotIn("source_enabled", found)

    async def test_an_unrequested_script_source_adds_no_finding(self):
        await self.setup_family(findings=lambda case: (case.gap("a"),), calls=lambda case: (case.call,))
        data = (await self.integrity(source_types=[item for item in ALL_SOURCES if item != "script"])).data
        self.assertFalse(of(data, "script"))
        self.assertNotIn("script", data["findings_by_source_type"])

    async def test_unrequested_script_dynamics_are_counted_outside_the_scope(self):
        others = [item for item in ALL_SOURCES if item != "script"]
        await self.setup_family()
        before = (await self.integrity(source_types=others)).data["dynamic_reference_summary"]
        planted_dynamics = (*self.dynamics, *(planted(self.dynamics[0], f"dynamic_{n}") for n in range(3)))
        self.replace_scripts(dynamic_references=planted_dynamics)
        after = (await self.integrity(source_types=others)).data["dynamic_reference_summary"]
        self.assertEqual(after["outside_requested_scope_count"] - before["outside_requested_scope_count"], 3)
        self.assertEqual(after["unresolved_in_requested_scope_count"],
                         before["unresolved_in_requested_scope_count"])


class SeverityTests(Harness):
    async def test_a_script_entity_state_never_sets_severity(self):
        findings = {}
        for state in ("off", "on"):
            await self.setup_home(home(scripts=ui_scripts(state=state)))
            findings[state] = of((await self.integrity()).data, "script", "missing_entity_reference")
        self.assertEqual(findings["off"], findings["on"])
        for item in findings["on"]:
            self.assertEqual(item["severity"], "medium")
            self.assertNotIn("source_enabled", item)
            self.assertNotIn("enabled", item["explanation"])
            self.assertNotIn("disabled", item["explanation"])

    async def test_a_template_finding_is_not_raised_by_state(self):
        await self.setup_home()
        [found] = of((await self.integrity()).data, "template", "missing_entity_reference")
        self.assertEqual((found["severity"], found["target_entity_id"]), ("medium", MISSING_TEMPLATE))
        self.assertNotIn("source_enabled", found)


SHORT_CALLER = "automation.synthetic_short_caller_482"
CALLED = "script.synthetic_ui_registry"


def short_caller(state, *extra):
    """An automation whose only script action is ``action: script.<key>``.

    Its trigger names no entity, so without ``extra`` the call is the
    automation's only finding and no other finding lends it a state.
    """
    return record(SHORT_CALLER, {
        "id": "synthetic_short_caller_482", "alias": "Synthetic short caller",
        "trigger": [{"platform": "time_pattern", "minutes": "/5"}],
        "action": [{"action": CALLED}, *extra],
    }, state=state)


class CallerStateTests(Harness):
    """Cursor r1 HAMCP482-R1-01: a call finding with no copy at its path."""

    async def setup_caller(self, state, *extra):
        ha = home()
        ha.scripts[CALLED]["state"] = "unavailable"
        ha.automations[SHORT_CALLER] = short_caller(state, *extra)
        await self.setup_home(ha)

    def calls(self, data):
        return [item for item in of(data, "automation") if item.get("target_entity_id") == CALLED]

    async def test_an_enabled_caller_keeps_its_severity_without_a_copy(self):
        await self.setup_caller("on")
        self.assertFalse([item for item in self.index.snapshot.findings
                          if item.source_id == "synthetic_short_caller_482"])
        [found] = self.calls((await self.integrity()).data)
        self.assertEqual(found["configuration_paths"], ["$.action[0].action"])
        self.assertEqual((found["severity"], found["source_enabled"]), ("medium", True))

    async def test_a_disabled_caller_without_a_copy_is_low(self):
        await self.setup_caller("off")
        [found] = self.calls((await self.integrity()).data)
        self.assertEqual((found["severity"], found["source_enabled"]), ("low", False))

    async def test_a_call_takes_the_state_of_its_source_in_the_same_index(self):
        await self.setup_caller("on", turn_on(MISSING_AUTOMATION))
        # The current state changes after the index build: the call agrees
        # with its automation's other findings, which come from that build.
        self.ha.automations[SHORT_CALLER]["state"] = "off"
        data = (await self.integrity()).data
        [found] = self.calls(data)
        [sibling] = [item for item in of(data, "automation", "missing_entity_reference")
                     if item.get("target_entity_id") == MISSING_AUTOMATION
                     and item.get("source_id") == "synthetic_short_caller_482"]
        self.assertEqual(found["source_enabled"], True)
        self.assertEqual(
            (found["source_enabled"], found.get("source_name")),
            (sibling["source_enabled"], sibling.get("source_name")),
        )


class WithdrawalTests(Harness):
    async def test_withdrawn_authority_keeps_only_yaml_scripts(self):
        await self.setup_home()
        self.script_reader.active = False
        output = await self.integrity(include_orphan_candidates=True)
        data = output.data
        row = rows(data)["script"]
        self.assertEqual((row["completeness"], row["provider"]), ("partial", "mounted_configuration"))
        self.assertIn("Script provider authority changed; cached script evidence is withheld.", row["warnings"])
        # The YAML copy of a loaded script returns once the loaded read is
        # withheld; nothing read only through the script reader remains.
        self.assertEqual(sorted({item["source_id"] for item in of(data, "script")}),
                         ["synthetic_ui_gap", "synthetic_yaml_gap"])
        # Its reference withheld, the registry-only target is a candidate,
        # and the script source qualifies every candidate.
        orphans = {item["target_entity_id"] for item in data["findings"]
                   if item["finding_type"] == "orphan_registry_candidate"}
        self.assertEqual(orphans, {ORPHAN, SCRIPT_ONLY_REGISTRY})
        self.assertIn("script", qualifier(output))

    async def test_withdrawn_authority_without_yaml_scripts_is_failed(self):
        await self.setup_home(documents=NO_SCRIPT_DOCUMENTS)
        self.script_reader.active = False
        data = (await self.integrity()).data
        row = rows(data)["script"]
        self.assertEqual(row["completeness"], "failed")
        self.assertGreaterEqual(row["failed_items"], 1)
        self.assertFalse(of(data, "script"))

    async def test_a_read_yaml_script_without_references_keeps_the_row_partial(self):
        for name, withdraw, script_reader in (
            ("no_script_reader", False, False), ("withdrawn", True, True),
        ):
            with self.subTest(name=name):
                await self.setup_home(documents=DEVICE_ONLY_DOCUMENTS, script_reader=script_reader)
                self.script_reader.active = not withdraw
                data = (await self.integrity()).data
                row = rows(data)["script"]
                self.assertEqual((row["completeness"], row["provider"]),
                                 ("partial", "mounted_configuration"))
                # No device or area target is resolved.
                self.assertFalse(of(data, "script"))

    async def test_a_counted_yaml_script_without_yaml_authority_is_failed(self):
        # Cursor r2 HAMCP482-R2-01: a retired YAML route keeps its count and
        # provider in the profile; the unreadable row must not lend them.
        await self.setup_home(documents=DEVICE_ONLY_DOCUMENTS, script_reader=False)
        snapshot = self.index.snapshot
        self.assertGreaterEqual(snapshot.global_sources.profile["yaml"]["script_sources"], 1)
        self.index.snapshot = replace(snapshot, global_sources=replace(
            snapshot.global_sources, yaml_authority_current=lambda: False))
        data = (await self.integrity()).data
        row = rows(data)["script"]
        self.assertEqual((row["completeness"], row["provider"]), ("failed", "none"))
        self.assertFalse(of(data, "script"))

    async def test_the_script_row_is_never_unavailable(self):
        scenarios = {
            "read": {},
            "withdrawn": {"withdraw": True},
            "withdrawn_no_yaml_scripts": {"withdraw": True, "documents": NO_SCRIPT_DOCUMENTS},
            "no_script_reader": {"script_reader": False},
            "no_readers": {"script_reader": False, "yaml_reader": False},
            "no_yaml_reader": {"yaml_reader": False},
        }
        for name, options in scenarios.items():
            with self.subTest(name=name):
                withdraw = options.pop("withdraw", False)
                await self.setup_home(**options)
                self.script_reader.active = not withdraw
                row = rows((await self.integrity()).data)["script"]
                self.assertIn(row["completeness"], {"partial", "failed"})

    async def test_a_withheld_script_identity_fails_its_row_without_naming_it(self):
        await self.setup_home()
        before = rows((await self.integrity()).data)["script"]["failed_items"]
        findings = self.index.snapshot.script_diagnostics.findings
        planted = replace(findings[0], source_id=f"synthetic_{SECRET}", evidence_id="ev_synthetic_withheld")
        self.replace_scripts(findings=(*findings, planted))
        data = (await self.integrity()).data
        self.assertNotIn(SECRET, json.dumps(data))
        row = rows(data)["script"]
        self.assertEqual(row["completeness"], "partial")
        self.assertEqual(row["failed_items"], before + 1)
        self.assertNotIn("ev_synthetic_withheld", json.dumps(data))


def qualifier(output) -> list[str]:
    prefix = "Orphan registry candidates may include entities referenced by incompletely read sources: "
    [text] = [item for item in output.warnings if item.startswith(prefix)]
    return text[len(prefix):].rstrip(".").split(", ")


class OrphanTests(Harness):
    async def test_a_script_reference_clears_a_candidate_and_script_and_template_qualify(self):
        await self.setup_home()
        output = await self.integrity(include_orphan_candidates=True)
        orphans = {item["target_entity_id"] for item in output.data["findings"]
                   if item["finding_type"] == "orphan_registry_candidate"}
        self.assertEqual(orphans, {ORPHAN})
        named = qualifier(output)
        self.assertIn("script", named)
        self.assertIn("template", named)

    async def test_a_filtered_request_omits_candidates(self):
        await self.setup_home()
        output = await self.integrity(source_types=[item for item in ALL_SOURCES if item != "script"],
                                      include_orphan_candidates=True)
        self.assertFalse([item for item in output.data["findings"]
                          if item["finding_type"] == "orphan_registry_candidate"])
        self.assertIn("Orphan registry candidates were omitted because source filtering excluded "
                      "configuration source types.", output.warnings)


class IdentityTests(Harness):
    async def test_changed_script_evidence_makes_a_cursor_stale(self):
        await self.setup_home()
        first = (await self.integrity(limit=1)).data
        cursor = first["pagination"]["next_cursor"]
        self.assertTrue(cursor)
        self.replace_scripts(fingerprint="synthetic-changed-script-evidence")
        with self.assertRaises(GovernanceError) as raised:
            await self.integrity(limit=1, cursor=cursor)
        self.assertEqual(raised.exception.code, ErrorCode.STALE_CURSOR)
        self.assertEqual(raised.exception.details["reason"], "diagnostic_evidence_changed")

    async def test_unchanged_script_evidence_keeps_the_cursor(self):
        await self.setup_home()
        cursor = (await self.integrity(limit=1)).data["pagination"]["next_cursor"]
        second = (await self.integrity(limit=1, cursor=cursor)).data
        self.assertEqual(len(second["findings"]), 1)

    async def test_script_evidence_changed_before_commit_refuses_the_page(self):
        await self.setup_home()
        fetch = self.provider.fetch

        async def fetch_then_change(*args, **kwargs):
            bundle = await fetch(*args, **kwargs)
            self.replace_scripts(fingerprint="synthetic-changed-before-commit")
            return bundle

        # A first page with more to come commits a snapshot.
        with patch.object(self.provider, "fetch", fetch_then_change):
            with self.assertRaises(GovernanceError) as raised:
                await self.integrity(limit=1)
        self.assertEqual(raised.exception.code, ErrorCode.ANALYSIS_UNAVAILABLE)
        self.assertEqual(raised.exception.details["reason"], "index_changed_before_snapshot_commit")


class TemplateAndSchemaTests(Harness):
    async def test_yaml_dynamics_stay_a_count_gap(self):
        await self.setup_home()
        data = (await self.integrity()).data
        self.assertFalse(of(data, "template", "unresolved_dynamic_reference"))
        self.assertIn("template_dynamic_reference_unresolved: 1", rows(data)["template"]["warnings"])

    async def test_templates_join_the_partition_budget(self):
        await self.setup_home()
        partition = self.index.snapshot.global_sources.visible().findings
        with patch.object(integrity_provider, "MAX_PARTITION_REFERENCES", 0):
            data = (await self.integrity()).data
        self.assertFalse(of(data, "template") + of(data, "scene"))
        matrix = rows(data)
        for source_type in ("template", "scene"):
            count = sum(1 for item in partition if item.source_type == source_type)
            self.assertGreater(count, 0, source_type)
            self.assertEqual(matrix[source_type]["completeness"], "partial", source_type)
            self.assertIn(f"integrity_partition_reference_limit: {count}", matrix[source_type]["warnings"])

    async def test_the_reply_keeps_its_schema(self):
        await self.setup_home()
        data = (await self.integrity()).data
        self.assertNotIn("findings_by_source", data)
        self.assertGreaterEqual(data["findings_by_source_type"]["script"], 1)
        self.assertGreaterEqual(data["findings_by_source_type"]["template"], 1)
        self.assertEqual(data["finding_count"], len(data["findings"]))

    async def test_no_options_flow_and_no_write_is_sent(self):
        await self.setup_home()
        await self.integrity(include_orphan_candidates=True)
        sent = [*map(str, self.rest.sent), *self.websocket.sent, *map(str, self.sent_paths())]
        self.assertTrue(self.rest.sent and self.websocket.sent)
        self.assertFalse([item for item in sent if "options" in item or "flow" in item])
        self.assertEqual({method for method, _ in self.rest.sent}, {"GET"})


if __name__ == "__main__":
    unittest.main()
