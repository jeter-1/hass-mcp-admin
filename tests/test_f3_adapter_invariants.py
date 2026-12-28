"""F3-A isolation, metadata, and compatibility invariants."""

from __future__ import annotations

import ast
import importlib.util
from pathlib import Path
import sys
import unittest

import yaml


ROOT = Path(__file__).resolve().parents[1]
BETA_DIR = ROOT / "hass_mcp_engineering_beta"
RUNTIME = BETA_DIR / "ha_mcp_engineering"
sys.path.insert(0, str(BETA_DIR))

from ha_mcp_engineering.capabilities import (  # noqa: E402
    CAPABILITIES,
    PLANNED_CAPABILITIES,
)
from ha_mcp_engineering.governance.models import ChangeOperation  # noqa: E402
from ha_mcp_engineering.governance.task_models import (  # noqa: E402
    TASK_SCHEMA_VERSION,
)
from ha_mcp_engineering.tools import registered_tools  # noqa: E402
from ha_mcp_engineering.tools.registry import (  # noqa: E402
    get_registered_server,
)
from ha_mcp_engineering.upstream_tool_policy import (  # noqa: E402
    validate_reviewed_release_evidence,
)
from ha_mcp_engineering.version import SERVER_VERSION  # noqa: E402

PROMOTION_SPEC = importlib.util.spec_from_file_location(
    "f3_adapter_release_authority",
    ROOT / "scripts" / "promote_next_release.py",
)
PROMOTION_MODULE = importlib.util.module_from_spec(PROMOTION_SPEC)
assert PROMOTION_SPEC.loader is not None
PROMOTION_SPEC.loader.exec_module(PROMOTION_MODULE)


class F3AdapterIsolationTests(unittest.TestCase):
    def test_only_reviewed_adapter_and_integration_packages_import_f3_core(self):
        forbidden_modules = {
            "ha_mcp_engineering.f3",
            "f3.executor",
            "f3.locks",
            "f3.persistence",
        }
        for path in sorted(RUNTIME.rglob("*.py")):
            if any(
                RUNTIME / package in path.parents
                for package in (
                    "f3",
                    "f3_configuration",
                    "f3_dashboard",
                    "f3_runtime",
                )
            ):
                continue
            if path.relative_to(RUNTIME).as_posix() in {"fan/service.py", "fan/locks.py", "fan/audit.py",
                                                          "governance/configuration_reverification.py",
                                                          "governance/set_aside.py"}:
                # Exact reviewed action/observation owners of the same F3 primitives.
                # HAMCP-777: set_aside.py reads the lock rows a damaged change can still need.
                continue
            tree = ast.parse(path.read_text(encoding="utf-8"))
            imported: set[str] = set()
            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    imported.update(alias.name for alias in node.names)
                elif isinstance(node, ast.ImportFrom) and node.module:
                    imported.add(node.module)
            with self.subTest(path=path.relative_to(ROOT)):
                self.assertFalse(
                    any(
                        value in forbidden_modules
                        or value.startswith("ha_mcp_engineering.f3.")
                        for value in imported
                    )
                )

    def test_the_start_survey_takes_only_the_lock_row_parts_of_f3(self):
        # HAMCP-777: set_aside.py is left out of the test above. It judges stored
        # records at the start and must never be able to send, so what it takes from
        # the F3 packages is closed here, wherever in the file the import stands.
        package = "ha_mcp_engineering.governance"
        source = (RUNTIME / "governance" / "set_aside.py").read_text(encoding="utf-8")
        taken: set[tuple[str, str]] = set()
        for node in ast.walk(ast.parse(source)):
            if isinstance(node, ast.Import):
                taken.update((alias.name, "") for alias in node.names)
            elif isinstance(node, ast.ImportFrom):
                module = importlib.util.resolve_name(
                    "." * node.level + (node.module or ""), package
                )
                taken.update((module, alias.name) for alias in node.names)
        from_f3 = {
            (module, name)
            for module, name in taken
            if any(part.startswith("f3") for part in (*module.split("."), name))
        }
        self.assertEqual(
            from_f3,
            {
                ("ha_mcp_engineering.f3.contracts", "LockMode"),
                ("ha_mcp_engineering.f3.contracts", "LockRequest"),
                ("ha_mcp_engineering.f3.contracts", "LockScope"),
                ("ha_mcp_engineering.f3.locks", "LockReservation"),
                ("ha_mcp_engineering.f3.locks", "SetAsideLocks"),
                ("ha_mcp_engineering.f3.locks", "SetAsideStep"),
                ("ha_mcp_engineering.f3.locks", "normalize_lock_requests"),
                ("ha_mcp_engineering.f3.models", "LockRecord"),
                ("ha_mcp_engineering.f3_runtime.repository", "CHILD_EXECUTION_NAMESPACE"),
                ("ha_mcp_engineering.f3_runtime.repository", "ChildExecutionRepository"),
                ("ha_mcp_engineering.f3_runtime.repository", "canonical_hash"),
                ("ha_mcp_engineering.f3_runtime.repository", "declared_record_operation"),
            },
        )

    def test_source_tool_and_schema_contract_has_only_approved_dashboard_additions(self):
        local_tools = registered_tools(get_registered_server())
        self.assertEqual(len(CAPABILITIES), 25)
        # HAMCP-155: +1 inactive create_configuration_delete_plan (after HAMCP-165).
        # HAMCP-232/145: +4 inactive create_helper_options_plan,
        # create_input_select_option_plan, list_script_traces, get_script_trace.
        # HAMCP-106: +1 inactive create_dashboard_metadata_plan.
        # HAMCP-071: +1 inactive create_scene_configuration_plan.
        # HAMCP-253: +1 read-only inspect_governance_record.
        # HAMCP-229: +1 read-only automation_reliability_batch_analysis.
        # HAMCP-290: +1 read-only get_marketplace_inventory.
        # HAMCP-134: +1 read-only get_security_metadata.
        # HAMCP-297: +1 control_device_configuration.
        # HAMCP-231: +1 read-only get_thread_matter_topology.
        # HAMCP-476: +1 read-only get_automation_run_counts.
        # HAMCP-501 W6: +1 read-only native ha_search.
        # HAMCP-519: +1 read-only get_helper_settings.
        # HAMCP-547: +1 read-only get_statistics, +1 read-only get_state_runs.
        # HAMCP-445: +1 read-only list_scenes.
        # HAMCP-591: +3 read-only list_labels, list_categories, list_groups.
        # HAMCP-591: +1 read-only list_helpers.
        # HAMCP-591: +2 read-only list_dashboard_resources, get_assistant_exposure.
        # HAMCP-591: +2 read-only list_zones, list_todo_lists.
        # HAMCP-591: +1 read-only get_system_health.
        # HAMCP-591: +1 read-only get_overview.
        # HAMCP-592 PR-5: +1 read-only get_script_config.
        # HAMCP-600: +1 read-only list_assistant_exposure.
        self.assertEqual(len(local_tools) - len(CAPABILITIES), 91)  # HAMCP-860: + native ha_get_app; HAMCP-690: - run_held_read_canary; HAMCP-644: + create_config_entry_reload_plan; HAMCP-642: + native ha_config_get_yaml (its delegated route stays aliased until HAMCP-652); HAMCP-621: + list_themes
        self.assertEqual(len(local_tools), 116)  # HAMCP-860: + native ha_get_app; HAMCP-690: - run_held_read_canary; HAMCP-644: + create_config_entry_reload_plan; HAMCP-600: + list_assistant_exposure; HAMCP-645: + 8 native reads (config entries, repairs, dead entities, config flows, persons, to-do items, scene config, calendar events); HAMCP-640: + ha_get_skill_guide (native skill library); HAMCP-621: + list_themes
        self.assertEqual(len(PLANNED_CAPABILITIES), 0)
        self.assertEqual(TASK_SCHEMA_VERSION, 1)
        self.assertEqual(
            {item.value for item in ChangeOperation},
            {
                "create_automation",
                "update_automation",
                "configuration_plan",
                "update_dashboard",
                "create_full_backup",
                "controlled_reload",
                "restart_addon",
                "restart_self_addon",
                "start_addon",
                "stop_addon",
                "update_addon",
                "set_addon_options",
                "restart_home_assistant",
                "set_input_boolean_state",
                # HAMCP-145: runtime-only, pending signed admission.
                "set_input_select_option",
            },
        )

    def test_versions_and_secure_dependency_pins_are_unchanged(self):
        beta_config = yaml.safe_load(
            (BETA_DIR / "config.yaml").read_text(encoding="utf-8")
        )
        stable_config = yaml.safe_load(
            (ROOT / "hass_mcp_admin" / "retired-addon-config.yaml").read_text(
                encoding="utf-8"
            )
        )
        requirements = (
            BETA_DIR / "requirements.txt"
        ).read_text(encoding="utf-8").splitlines()
        advertised_version = PROMOTION_MODULE.advertised_version(ROOT)
        self.assertEqual(SERVER_VERSION, advertised_version)
        self.assertEqual(beta_config["version"], advertised_version)
        self.assertEqual(stable_config["version"], "1.1.2")
        self.assertIn("aiohttp==3.14.4", requirements)
        self.assertIn("cryptography==50.0.0", requirements)

    def test_exact_upstream_release_accounting_is_unchanged(self):
        registry = validate_reviewed_release_evidence(repository_root=ROOT)
        # HAMCP-437 I2a-D: the shipped registry reviews only 9.2.0 (the
        # 7.14.2 and 8.0.0 rows are retired); its accounting is pinned here.
        self.assertEqual(tuple(registry.by_version), ("9.2.0",))
        release = registry.by_version["9.2.0"]
        self.assertEqual(len(release.tool_contracts), 77)
        self.assertEqual(
            release.policy.classification_counts["automatic_read"], 27
        )
        self.assertEqual(
            release.policy.classification_counts["held_for_canary"], 1
        )
        held = {
            item.upstream_name
            for item in release.policy.tools
            if item.classification == "held_for_canary"
        }
        self.assertEqual(held, {"ha_get_operation_status"})


if __name__ == "__main__":
    unittest.main()
