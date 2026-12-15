"""HAMCP-580 R1-01 (release 2.18.0, B3): template entity script fields.

Cursor r1 on #749 found that a template switch's ``turn_on`` and ``turn_off``
were never walked for service names, while integrity reported template service
coverage as ``checked``. The architect ruled option (a): a per-platform
``TEMPLATE_SCRIPT_FIELDS`` walk, never a blind union, with alarm's ``trigger``
collision named in a test.

Core 2026.12.2 (9bb855bb) ``template/<platform>.py`` ``SCRIPT_FIELDS`` is the
source of the table. These tests prove:

* every platform family with script fields has each field walked, for its own
  platform only;
* an alarm panel's ``trigger`` script is walked, while a section's ``trigger``
  list is not, and the two never make the section's root ambiguous;
* a YAML template entity and a UI template helper both have their fields walked;
* a platform outside the table is a named gap, never a guess, and so is a
  ``use_blueprint`` section, whose scripts the blueprint supplies;
* integrity reports template service coverage as ``checked`` only when every
  platform's script fields were walked, and otherwise ``bounded`` with the
  named gap.

Every value is synthetic. No network, no live Home Assistant.
"""

from __future__ import annotations

from pathlib import Path
import sys
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "hass_mcp_engineering_beta"), str(ROOT), str(ROOT / "tests")]

from ha_mcp_engineering.dependency import extraction  # noqa: E402
from ha_mcp_engineering.dependency import ui_template_helpers as uth  # noqa: E402
from ha_mcp_engineering.dependency import yaml_sources as ys  # noqa: E402
from ha_mcp_engineering.dependency.extraction import (  # noqa: E402
    TEMPLATE_SCRIPT_FIELDS,
    extract_service_references,
)
from tests.test_hamcp579_service_names import (  # noqa: E402
    MISSING_SERVICE,
    PRESENT_SERVICE,
    Harness,
    found_in,
    service_automation,
    service_home,
)
from tests.test_hamcp580_ui_template_helpers import (  # noqa: E402
    ENTRY,
    OTHER_HELPER,
    SWITCH_TARGET,
    HelperCase,
    helper_row,
    stored_entry,
    switch_options,
)

ALARM_SERVICE = "synthetic_domain_580.alarm_trigger"
SECTION_SERVICE = "synthetic_domain_580.section_action"
# A service-shaped key on a section trigger entry: walking the trigger list would report it (R2-01).
TRIGGER_SERVICE = "synthetic_domain_580.hidden_in_trigger"
UNKNOWN = "service_reference_template_platform_unknown"
BLUEPRINT = "service_reference_template_blueprint_not_walked"
BLUEPRINT_SECTION = {
    "use_blueprint": {"path": "synthetic/blueprint_580.yaml", "input": {"synthetic": 1}},
    "name": "Synthetic blueprint template 580",
}


def service_for(platform: str, field: str) -> str:
    return f"synthetic_{platform}_580.{field}"


def walk(config: dict, platform: str | None) -> tuple[list, dict]:
    return extract_service_references(
        config, source_type="template", source_id="template[0].synthetic",
        source_entity_id=None, template_platform=platform,
    )


def calls(references) -> list[tuple[str, str]]:
    return sorted((item.service, item.config_path) for item in references)


class TheTable(unittest.TestCase):
    def test_every_template_platform_has_an_entry(self) -> None:
        """A platform added to the YAML or helper keys without fields would read as unknown."""

        self.assertLessEqual(set(ys.TEMPLATE_PLATFORM_KEYS), set(TEMPLATE_SCRIPT_FIELDS))
        self.assertLessEqual(set(uth.CONFIG_FLOW_TEMPLATE_TYPES), set(TEMPLATE_SCRIPT_FIELDS))
        self.assertLessEqual(set(ys.TEMPLATE_LEGACY_PLATFORMS.values()), set(TEMPLATE_SCRIPT_FIELDS))
        self.assertEqual(set(ys.TEMPLATE_LEGACY_PLATFORMS), set(ys.TEMPLATE_LEGACY_KEYS))

    def test_the_table_is_core_2026_12_2(self) -> None:
        self.assertEqual(
            {platform for platform, fields in TEMPLATE_SCRIPT_FIELDS.items() if not fields},
            {"binary_sensor", "device_tracker", "event", "image", "sensor", "weather"})
        self.assertEqual(TEMPLATE_SCRIPT_FIELDS["switch"], ("turn_off", "turn_on"))
        self.assertIn("trigger", TEMPLATE_SCRIPT_FIELDS["alarm_control_panel"])
        self.assertEqual(sum(len(fields) for fields in TEMPLATE_SCRIPT_FIELDS.values()), 76)


class EachPlatformFamily(unittest.TestCase):
    def test_each_script_field_of_each_platform_is_walked(self) -> None:
        for platform, fields in TEMPLATE_SCRIPT_FIELDS.items():
            if not fields:
                continue
            with self.subTest(platform=platform):
                config = {"name": f"Synthetic {platform}"}
                for field in fields:
                    config[field] = [{"action": service_for(platform, field)}]
                references, gaps = walk(config, platform)
                self.assertEqual(
                    calls(references),
                    sorted((service_for(platform, field), f"$.{field}[0].action") for field in fields))
                self.assertEqual(gaps, {})

    def test_a_single_step_field_is_walked_too(self) -> None:
        references, gaps = walk({"press": {"action": PRESENT_SERVICE}}, "button")
        self.assertEqual(calls(references), [(PRESENT_SERVICE, "$.press.action")])
        self.assertEqual(gaps, {})

    def test_only_the_platforms_own_fields_are_walked(self) -> None:
        """Never a union: a field of another platform is not a script here."""

        foreign = {"press": [{"action": MISSING_SERVICE}], "turn_on": [{"action": MISSING_SERVICE}],
                   "trigger": [{"action": MISSING_SERVICE}]}
        for platform in ("sensor", "binary_sensor", "select", "number"):
            with self.subTest(platform=platform):
                references, gaps = walk(dict(foreign), platform)
                self.assertEqual(references, [])
                self.assertEqual(gaps, {})

    def test_without_a_platform_only_the_action_list_is_walked(self) -> None:
        references, gaps = walk(
            {"action": [{"action": SECTION_SERVICE}], "turn_on": [{"action": MISSING_SERVICE}]}, None)
        self.assertEqual(calls(references), [(SECTION_SERVICE, "$.action[0].action")])
        self.assertEqual(gaps, {})

    def test_other_source_types_ignore_the_platform(self) -> None:
        references, gaps = extract_service_references(
            {"sequence": [{"action": PRESENT_SERVICE}], "turn_on": [{"action": MISSING_SERVICE}]},
            source_type="script", source_id="synthetic_580", source_entity_id=None,
            template_platform="switch")
        self.assertEqual(calls(references), [(PRESENT_SERVICE, "$.sequence[0].action")])
        self.assertEqual(gaps, {})

    def test_an_unknown_platform_is_a_named_gap(self) -> None:
        references, gaps = walk({"turn_on": [{"action": MISSING_SERVICE}]}, "synthetic_platform_580")
        self.assertEqual(references, [])
        self.assertEqual(gaps, {UNKNOWN: 1})


class AlarmTriggerCollision(HelperCase):
    """An alarm panel's ``trigger`` is a script; a section's ``trigger`` is its trigger list."""

    SECTION = (
        "template:\n"
        "  - trigger:\n"
        "      - trigger: time\n"
        "        at: \"00:00:00\"\n"
        f"        action: {TRIGGER_SERVICE}\n"
        "    action:\n"
        f"      - action: {SECTION_SERVICE}\n"
        "    sensor:\n"
        "      - name: synthetic_section_sensor_580\n"
        "        state: \"{{ 1 }}\"\n"
        "  - alarm_control_panel:\n"
        "      - name: synthetic_alarm_580\n"
        "        trigger:\n"
        f"          - action: {ALARM_SERVICE}\n"
        "        disarm:\n"
        f"          - action: {PRESENT_SERVICE}\n"
    )

    def test_the_documents_name_their_platform(self) -> None:
        from collections import Counter

        import yaml

        documents = ys._template_documents(yaml.safe_load(self.SECTION)["template"], "", Counter())
        self.assertEqual(
            [(source_id, platform) for source_id, _config, _uid, _name, platform in documents],
            [("template[0]", None), ("template[0].sensor[0]", "sensor"),
             ("template[1].alarm_control_panel[0]", "alarm_control_panel")])

    def test_the_alarm_trigger_is_walked_and_the_section_trigger_is_not(self) -> None:
        sources = self.collect(None, [], configuration=self.SECTION, options=None)
        stored = sources.service_references
        self.assertEqual(
            sorted((item.service, item.source_id, item.config_path) for item in stored.references),
            [(PRESENT_SERVICE, "template[1].alarm_control_panel[0]", "$.disarm[0].action"),
             (ALARM_SERVICE, "template[1].alarm_control_panel[0]", "$.trigger[0].action"),
             (SECTION_SERVICE, "template[0]", "$.action[0].action")])
        self.assertNotIn(TRIGGER_SERVICE, {item.service for item in stored.references})
        self.assertNotIn("service_reference_root_ambiguous", stored.gaps)
        self.assertEqual(stored.gaps, {})
        self.assertEqual(stored.documents.get("template"), 3)


class YamlAndHelperEntities(HelperCase):
    def test_a_yaml_switch_entity_has_its_turn_on_and_turn_off_walked(self) -> None:
        configuration = (
            "template:\n  - switch:\n      - name: synthetic_yaml_switch_580\n"
            "        state: \"{{ true }}\"\n"
            f"        turn_on:\n          - action: {service_for('switch', 'on')}\n"
            f"        turn_off:\n          - action: {service_for('switch', 'off')}\n"
        )
        sources = self.collect(None, [], configuration=configuration, options=None)
        self.assertEqual(
            calls(sources.service_references.references),
            [(service_for("switch", "off"), "$.turn_off[0].action"), (service_for("switch", "on"), "$.turn_on[0].action")])
        self.assertEqual(sources.service_references.gaps, {})

    def test_a_blueprint_section_is_counted_once_and_its_action_list_still_walked(self) -> None:
        configuration = (
            "template:\n  - use_blueprint:\n      path: synthetic/blueprint_580.yaml\n"
            "    action:\n"
            f"      - action: {SECTION_SERVICE}\n"
        )
        sources = self.collect(None, [], configuration=configuration, options=None)
        self.assertEqual(calls(sources.service_references.references), [(SECTION_SERVICE, "$.action[0].action")])
        self.assertEqual(sources.service_references.gaps, {BLUEPRINT: 1})
        self.assertNotIn(UNKNOWN, sources.service_references.gaps)

    def test_legacy_sensors_map_to_a_known_platform(self) -> None:
        configuration = (
            "template:\n  - sensors:\n      synthetic_legacy_580:\n"
            "        value_template: \"{{ 1 }}\"\n"
        )
        sources = self.collect(None, [], configuration=configuration, options=None)
        self.assertEqual(sources.service_references.references, ())
        self.assertNotIn(UNKNOWN, sources.service_references.gaps)

    def test_a_ui_switch_helper_has_its_turn_on_and_turn_off_walked(self) -> None:
        """The r1 case: ``core_config(switch_options())`` carries two scripts."""

        sources = self.collect([stored_entry(options=switch_options())], [helper_row(entity_id=OTHER_HELPER)])
        helper = [item for item in sources.service_references.references
                  if item.source_id == f"config_entry.{ENTRY}"]
        self.assertEqual(
            sorted((item.service, item.config_path, item.source_entity_id) for item in helper),
            [("switch.turn_off", "$.turn_off[0].action", OTHER_HELPER),
             ("switch.turn_on", "$.turn_on[0].action", OTHER_HELPER)])
        self.assertNotIn(UNKNOWN, sources.service_references.gaps)
        self.assertIn(SWITCH_TARGET, {item.target_entity_id for item in sources.findings})


def switch_section(service: str) -> dict:
    return {"switch": [{
        "name": "Synthetic switch 580", "unique_id": "synthetic_switch_580",
        "state": "{{ true }}",
        "turn_on": [{"action": service}],
        "turn_off": [{"action": PRESENT_SERVICE}],
    }]}


class IntegrityTemplateCoverage(Harness):
    async def template_check(self, *sections):
        await self.setup_home(
            service_home(service_automation("synthetic_s580", {"action": PRESENT_SERVICE})),
            documents={"template": list(sections)}, yaml_reader=True)
        reply = await self.integrity(source_types=["template"])
        return reply, reply.data["service_name_check"]

    async def test_a_missing_service_in_a_switch_script_is_found_and_checked(self):
        reply, check = await self.template_check(switch_section(MISSING_SERVICE))
        self.assertEqual([MISSING_SERVICE], [item[0] for item in found_in(reply, "template")])
        row = check["sources"]["template"]
        self.assertEqual("checked", row["coverage"])
        self.assertEqual(2, row["literal_references"])
        self.assertNotIn(UNKNOWN, check["bounded"])
        self.assertNotIn(BLUEPRINT, check["bounded"])

    async def test_a_blueprint_section_is_bounded_and_named(self):
        reply, check = await self.template_check(switch_section(MISSING_SERVICE), BLUEPRINT_SECTION)
        self.assertEqual([MISSING_SERVICE], [item[0] for item in found_in(reply, "template")])
        self.assertEqual("bounded", check["sources"]["template"]["coverage"])
        self.assertEqual(1, check["bounded"][BLUEPRINT])

    async def test_a_platform_whose_fields_are_not_known_is_bounded_and_named(self):
        fields = {key: value for key, value in TEMPLATE_SCRIPT_FIELDS.items() if key != "switch"}
        with patch.object(extraction, "TEMPLATE_SCRIPT_FIELDS", fields):
            reply, check = await self.template_check(switch_section(MISSING_SERVICE))
        self.assertEqual([], found_in(reply, "template"))
        self.assertEqual("bounded", check["sources"]["template"]["coverage"])
        self.assertEqual(1, check["bounded"][UNKNOWN])

    async def test_other_source_types_stay_checked_beside_an_unknown_template_platform(self):
        fields = {key: value for key, value in TEMPLATE_SCRIPT_FIELDS.items() if key != "switch"}
        with patch.object(extraction, "TEMPLATE_SCRIPT_FIELDS", fields):
            await self.setup_home(
                service_home(service_automation("synthetic_t580", {"action": MISSING_SERVICE})),
                documents={"template": [switch_section(PRESENT_SERVICE)]}, yaml_reader=True)
        check = (await self.integrity(source_types=["automation", "template"])).data["service_name_check"]
        self.assertEqual("checked", check["sources"]["automation"]["coverage"])
        self.assertEqual("bounded", check["sources"]["template"]["coverage"])


if __name__ == "__main__":
    unittest.main()
