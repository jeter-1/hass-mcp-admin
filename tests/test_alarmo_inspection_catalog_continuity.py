"""Baseline-derived old descriptors and one additive native read descriptor."""

import hashlib
import json
import unittest

from test_integration_inspection_contract import FIXTURES, c
from ha_mcp_engineering.tools.registry import ENGINEERING_STATIC_TOOL_COUNT, get_registered_server
from ha_mcp_engineering.ha_core_readmission.routes import static_tool_requirements
from ha_mcp_engineering.providers.routing import routing_for_tool, CapabilityRoute


# HAMCP-171 (2.4.1-beta.18) adds exactly one optional input to
# get_server_health and two description lines documenting it. Every other part
# of that descriptor must still equal the historical baseline, so strip only
# that reviewed property and text before comparing.
HAMCP171_DEEP_STORAGE_AUDIT = {"default": False, "title": "Deep Storage Audit", "type": "boolean"}
HAMCP171_DESCRIPTION_LINES = (
    "    Set deep_storage_audit=True to discard the in-memory safety verdicts and\n"
    "    re-validate every persisted plan record (slower; read-only).\n"
)


def _without_hamcp171_deep_storage_audit(case, descriptor):
    descriptor = json.loads(json.dumps(descriptor))
    properties = descriptor["inputSchema"]["properties"]
    case.assertEqual(properties.pop("deep_storage_audit"), HAMCP171_DEEP_STORAGE_AUDIT)
    case.assertEqual(descriptor["description"].count(HAMCP171_DESCRIPTION_LINES), 1)
    descriptor["description"] = descriptor["description"].replace(HAMCP171_DESCRIPTION_LINES, "")
    return descriptor


# HAMCP-225 (2.4.1-beta.39) sanitizes get_automation_trace output and adds
# one disclosure to its description; its input schema is unchanged. Strip only
# that reviewed text before comparing with the historical baseline.
HAMCP225_TRACE_DESCRIPTION = (
    " Engineering withholds credential-like and\n"
    "    known-secret values and shortens strings over 2,000 characters; such a\n"
    "    trace is marked partial and names the withheld categories. A value an\n"
    "    automation resolved from !secret is withheld only when it matches a\n"
    "    credential pattern."
)


def _without_hamcp225_trace_disclosure(case, descriptor):
    descriptor = json.loads(json.dumps(descriptor))
    case.assertEqual(descriptor["description"].count(HAMCP225_TRACE_DESCRIPTION), 1)
    descriptor["description"] = descriptor["description"].replace(HAMCP225_TRACE_DESCRIPTION, "")
    return descriptor


# HAMCP-242 (2.4.1-beta.44) adds one paragraph to the get_server_health
# description documenting the degraded Core-authority block; its input schema
# is unchanged. Strip only that reviewed text before comparing.
HAMCP242_HEALTH_DESCRIPTION = (
    "\n"
    "    home_assistant_core_authority carries projection_degraded and\n"
    "    projection_reason_code only when Engineering refuses an inconsistent Core\n"
    "    projection. The block then omits the partition counts, disposition,\n"
    "    withheld_capabilities, withheld_capabilities_truncated and\n"
    "    count_semantics, and the overall call still succeeds.\n"
)


def _without_hamcp242_health_disclosure(case, descriptor):
    descriptor = json.loads(json.dumps(descriptor))
    case.assertEqual(descriptor["description"].count(HAMCP242_HEALTH_DESCRIPTION), 1)
    descriptor["description"] = descriptor["description"].replace(HAMCP242_HEALTH_DESCRIPTION, "")
    return descriptor


class CatalogTests(unittest.IsolatedAsyncioTestCase):
    async def test_all_55_existing_descriptors_identical_exactly_one_added(self):
        expected = json.loads((FIXTURES / "beta10_catalog_baseline.json").read_text())["baseline_descriptors_sha256"]
        actual = {tool.name: tool.model_dump(mode="json", exclude_none=True) for tool in await get_registered_server().list_tools()}
        self.assertEqual(set(actual) - set(expected), {"get_integration_inspection", "capture_automation_baseline", "dashboard_integrity_analysis",
                                                          "create_entity_metadata_plan", "get_backup_inventory",
                                                          "get_recorder_settings", "get_unregistered_entities",
                                                          "get_configuration_definitions",
                                                          "get_incident_logs", "get_history_slices",
                                                          "create_entity_availability_exposure_plan",
                                                          "create_label_plan",
                                                          "create_configuration_delete_plan",
                                                          "create_helper_options_plan",
                                                          "create_dashboard_metadata_plan",
                                                          "create_scene_configuration_plan",
                                                          "create_input_select_option_plan",
                                                          "list_script_traces", "get_script_trace",
                                                          "capture_automation_trace",
                                                          "list_trace_snapshots",
                                                          "get_trace_snapshot",
                                                          "set_automation_trace_watch",
                                                          "compare_automation_baselines",
                                                          "control_helper",  # + HAMCP-311
                                                          "control_device_configuration",  # + HAMCP-297
                                                          "automation_reliability_batch_analysis",  # + HAMCP-229
                                                          "inspect_governance_record",
                                                          "get_marketplace_inventory",  # + HAMCP-290
                                                          "get_security_metadata",  # + HAMCP-134
                                                          "get_thread_matter_topology",  # + HAMCP-231
                                                          "get_automation_run_counts",  # + HAMCP-476
                                                          "ha_search",  # + HAMCP-501 W6 (native search)
                                                          "get_helper_settings",  # + HAMCP-519
                                                          "get_statistics",  # + HAMCP-547
                                                          "get_state_runs",  # + HAMCP-547
                                                          "list_scenes",  # + HAMCP-445
                                                          "list_labels", "list_categories", "list_groups",  # + HAMCP-591
                                                          "list_helpers",  # + HAMCP-591
                                                          "list_dashboard_resources",  # + HAMCP-591
                                                          "get_assistant_exposure",  # + HAMCP-591
                                                          "list_zones",  # + HAMCP-591
                                                          "list_todo_lists",  # + HAMCP-591
                                                          "get_system_health",  # + HAMCP-591
                                                          "get_overview",  # + HAMCP-591
                                                          "get_script_config",  # + HAMCP-592 PR-5
                                                          "list_assistant_exposure",  # + HAMCP-600
                                                          "create_config_entry_reload_plan",  # + HAMCP-644
                                                          "list_config_entries", "list_config_flows",  # + HAMCP-645
                                                          "list_repairs", "list_dead_entities",  # + HAMCP-645
                                                          "get_calendar_events", "get_scene_config",  # + HAMCP-645
                                                          "get_todo_items", "list_persons",  # + HAMCP-645
                                                          "list_themes",  # + HAMCP-621
                                                          "ha_config_get_yaml",  # + HAMCP-642 (native; was delegated)
                                                          "ha_get_skill_guide",  # + HAMCP-640 (D28; native)
                                                          "ha_get_app"})  # + HAMCP-809 (A2; native)
        # HAMCP-690 (D77): the held read canary is retired, the only removal.
        self.assertEqual(set(expected) - set(actual), {"run_held_read_canary"})
        # HAMCP-809 is undone first: it is the only change to create_addon_restart_plan.
        from hamcp809_descriptor_changes import without_hamcp809_descriptor_changes  # + HAMCP-809
        actual = without_hamcp809_descriptor_changes(self, actual)
        # HAMCP-686 is undone next: it is the newest change to list_blueprints.
        from hamcp686_descriptor_changes import without_hamcp686_descriptor_changes  # + HAMCP-686
        actual = without_hamcp686_descriptor_changes(self, actual)
        # HAMCP-680 is undone next: it is the newest change to get_automation_config.
        from hamcp680_descriptor_changes import without_hamcp680_descriptor_changes  # + HAMCP-680
        actual = without_hamcp680_descriptor_changes(self, actual)
        # HAMCP-677 is undone next: it is the newest change to list_devices.
        from hamcp677_descriptor_changes import without_hamcp677_descriptor_changes  # + HAMCP-677
        actual = without_hamcp677_descriptor_changes(self, actual)
        # HAMCP-673 is undone next: it was the newest change to list_devices before 677.
        from hamcp673_descriptor_changes import without_hamcp673_descriptor_changes  # + HAMCP-673
        actual = without_hamcp673_descriptor_changes(self, actual)
        # HAMCP-640 is undone next: it is the newest change to its two dashboard tools.
        from hamcp640_descriptor_changes import without_hamcp640_descriptor_changes  # + HAMCP-640
        actual = without_hamcp640_descriptor_changes(self, actual)
        # HAMCP-632 is undone next: it is the newest change to the two trace tools.
        from hamcp632_descriptor_changes import without_hamcp632_descriptor_changes  # + HAMCP-632
        actual = without_hamcp632_descriptor_changes(self, actual)
        # HAMCP-594 is undone next: it is the newest change to get_dashboard_config.
        from hamcp594_descriptor_changes import without_hamcp594_descriptor_changes  # + HAMCP-594
        actual = without_hamcp594_descriptor_changes(self, actual)
        # HAMCP-582 is undone next: it is newer than every other change to its two tools.
        from hamcp582_descriptor_changes import without_hamcp582_descriptor_changes  # + HAMCP-582
        actual = without_hamcp582_descriptor_changes(self, actual)
        # HAMCP-710 is undone next: it is the newest change to render_template.
        from hamcp710_descriptor_changes import without_hamcp710_descriptor_changes  # + HAMCP-710
        actual = without_hamcp710_descriptor_changes(self, actual)
        # HAMCP-748 is undone next: it is the newest change to configuration_integrity_analysis.
        from hamcp753_descriptor_changes import without_hamcp753_descriptor_changes  # + HAMCP-753
        actual = without_hamcp753_descriptor_changes(self, actual)
        from hamcp748_descriptor_changes import without_hamcp748_descriptor_changes  # + HAMCP-748
        actual = without_hamcp748_descriptor_changes(self, actual)
        # HAMCP-592 is undone next: it is newer than every other change to its two tools.
        from hamcp592_descriptor_changes import without_hamcp592_descriptor_changes  # + HAMCP-592
        actual = without_hamcp592_descriptor_changes(self, actual)
        # HAMCP-541 is undone next: it is newer than every other change to its two tools.
        from hamcp541_descriptor_changes import without_hamcp541_descriptor_changes  # + HAMCP-541
        actual = without_hamcp541_descriptor_changes(self, actual)
        # HAMCP-578 is undone next: it is newer than every other change to its two tools.
        from hamcp578_descriptor_changes import without_hamcp578_descriptor_changes  # + HAMCP-578
        actual = without_hamcp578_descriptor_changes(self, actual)
        # HAMCP-546 is undone before HAMCP-446: its HAMCP-446 text is 446's 2.12.0 text.
        from hamcp546_descriptor_changes import without_hamcp546_descriptor_changes  # + HAMCP-546
        actual = without_hamcp546_descriptor_changes(self, actual)
        # HAMCP-446 is undone first: its 2.11.0 texts hold every earlier change.
        from hamcp446_descriptor_changes import without_hamcp446_descriptor_changes  # + HAMCP-446
        actual = without_hamcp446_descriptor_changes(self, actual)
        actual["get_server_health"] = _without_hamcp171_deep_storage_audit(self, actual["get_server_health"])
        actual["get_server_health"] = _without_hamcp242_health_disclosure(self, actual["get_server_health"])
        # HAMCP-425 and HAMCP-492 are undone first: their lines follow 473's and 508's.
        from hamcp425_descriptor_changes import without_hamcp425_descriptor_changes  # + HAMCP-425
        actual = without_hamcp425_descriptor_changes(self, actual)
        from hamcp226_228_descriptor_changes import without_hamcp226_descriptor_change
        from hamcp473_descriptor_changes import without_hamcp473_descriptor_change  # + HAMCP-473
        from hamcp579_descriptor_changes import without_hamcp579_descriptor_change  # + HAMCP-579
        actual["configuration_integrity_analysis"] = without_hamcp226_descriptor_change(
            self, without_hamcp473_descriptor_change(self, without_hamcp579_descriptor_change(
                self, actual["configuration_integrity_analysis"])))
        actual["get_automation_trace"] = _without_hamcp225_trace_disclosure(self, actual["get_automation_trace"])
        from hamcp247_descriptor_changes import without_hamcp247_descriptor_change
        actual["list_capabilities"] = without_hamcp247_descriptor_change(self, actual["list_capabilities"])
        from hamcp311_descriptor_changes import without_hamcp311_descriptor_changes  # + HAMCP-311
        actual = without_hamcp311_descriptor_changes(self, actual)
        from hamcp294_descriptor_changes import without_hamcp294_descriptor_changes  # + HAMCP-294
        actual = without_hamcp294_descriptor_changes(self, actual)
        from hamcp518_descriptor_changes import without_hamcp518_and_475_descriptor_changes  # + HAMCP-475, HAMCP-518
        actual = without_hamcp518_and_475_descriptor_changes(self, actual)
        from hamcp298_descriptor_changes import without_hamcp298_descriptor_changes  # + HAMCP-298
        actual = without_hamcp298_descriptor_changes(self, actual)
        from hamcp379_descriptor_changes import without_hamcp379_descriptor_changes  # + HAMCP-379
        actual = without_hamcp379_descriptor_changes(self, actual)
        from hamcp638_descriptor_changes import without_hamcp638_descriptor_changes  # + HAMCP-638
        actual = without_hamcp638_descriptor_changes(self, actual)
        from hamcp508_descriptor_changes import without_hamcp508_descriptor_changes  # + HAMCP-508
        actual = without_hamcp508_descriptor_changes(self, actual)
        from hamcp346_descriptor_changes import without_hamcp346_descriptor_changes  # + HAMCP-346
        actual = without_hamcp346_descriptor_changes(self, actual)
        for name, digest in expected.items():
            if name == "run_held_read_canary":  # - HAMCP-690
                continue
            self.assertEqual(hashlib.sha256(c.canonical(actual[name])).hexdigest(), digest, name)
        self.assertEqual(ENGINEERING_STATIC_TOOL_COUNT, 116)  # HAMCP-809: + native ha_get_app (A2); HAMCP-690: - run_held_read_canary; HAMCP-621: + list_themes; HAMCP-644: + create_config_entry_reload_plan; HAMCP-229 + HAMCP-290: + reliability batch, marketplace inventory; HAMCP-134: + security metadata; HAMCP-297: + device configuration; HAMCP-231: + thread/matter topology; HAMCP-476: + automation run counts; HAMCP-501 W6: + native ha_search; HAMCP-519: + helper settings; HAMCP-547: + statistics, state runs; HAMCP-445: + scene list; HAMCP-591: + label, category, group lists; HAMCP-591: + helper list; HAMCP-591: + dashboard resource list, assistant exposure; HAMCP-591: + zone list, to-do list list, system health, overview; HAMCP-592 PR-5: + script config; HAMCP-600: + list_assistant_exposure; HAMCP-645: + 8 native reads (config entries, repairs, dead entities, config flows, persons, to-do items, scene config, calendar events); HAMCP-640: + ha_get_skill_guide (native skill library)
        tool = actual["get_integration_inspection"]
        self.assertFalse(tool["inputSchema"]["additionalProperties"])
        self.assertEqual(set(tool["inputSchema"]["properties"]), {"alarm_entity_id", "integration", "limit", "cursor"})
        self.assertTrue(tool["annotations"]["readOnlyHint"])
        self.assertFalse(tool["annotations"]["destructiveHint"])
        self.assertFalse(tool["annotations"]["openWorldHint"])
        self.assertEqual(static_tool_requirements("get_integration_inspection"), c.CORE_REQUIREMENTS)
        route = routing_for_tool("get_integration_inspection")
        self.assertEqual(route.route, CapabilityRoute.ENGINEERING_NATIVE)
        self.assertEqual(route.preferred_provider, "engineering")
        self.assertEqual(route.fallback_providers, ())
