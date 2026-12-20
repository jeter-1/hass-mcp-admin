"""Closed Core capability requirements for existing Engineering routes."""

from __future__ import annotations

from dataclasses import dataclass
from types import MappingProxyType
from typing import Any, Mapping

from ..entity_ids import validate_entity_id
from .probe_profiles import (
    CoreProbeProfile, CHILD_DEVICE_PROBE_PROFILE,
    CHILD_DEVICE_NAME_PARTS_PROBE_PROFILE,
)


DEVICE_DEPENDENT_DELEGATED_TOOLS = frozenset(
    {
        "ha_get_device",
        "ha_get_entity",
        "ha_get_entity_exposure",
        "ha_get_overview",
        "ha_search",
    }
)

_F3_DASHBOARD_OPERATIONS = frozenset(
    {("update_existing_dashboard", "update_dashboard")}
)
_F3_TYPED_HELPER_OPERATIONS = frozenset(
    {("set_exact_input_boolean_state", "set_input_boolean_state")}
)
_F3_GOVERNED_CONFIGURATION_OPERATIONS = frozenset(
    {
        ("create_automation_configuration", "create_automation_configuration"),
        ("update_automation_configuration", "update_automation_configuration"),
        ("create_script_configuration", "create_script_configuration"),
        ("update_script_configuration", "update_script_configuration"),
        (
            "create_input_boolean_configuration",
            "create_input_boolean_configuration",
        ),
        (
            "update_input_boolean_configuration",
            "update_input_boolean_configuration",
        ),
        (
            "create_input_number_configuration",
            "create_input_number_configuration",
        ),
        (
            "update_input_number_configuration",
            "update_input_number_configuration",
        ),
        ("create_full_home_assistant_backup", "create_full_backup"),
        (
            "reload_home_assistant_configuration_domain",
            "controlled_reload",
        ),
        ("restart_installed_home_assistant_addon", "restart_addon"),
        ("restart_engineering_addon_self", "restart_self_addon"),
        ("start_installed_home_assistant_addon", "start_addon"),
        ("stop_installed_home_assistant_addon", "stop_addon"),
        ("update_installed_home_assistant_addon", "update_addon"),
        ("set_installed_home_assistant_addon_options", "set_addon_options"),
        ("restart_home_assistant_core", "restart_home_assistant"),
    }
)

_F3_CONTROLLED_RELOAD = (
    "reload_home_assistant_configuration_domain",
    "controlled_reload",
)
# HAMCP-695: the one exact config-entry read (``config_entries/get_single``).
CONFIG_ENTRY_READ_PROFILE = "core.config_entry_read"


def _config_entry_target(prepared: Any) -> bool:
    from ..providers.native_operational import is_config_entry_id

    target = getattr(prepared, "target", None)
    return is_config_entry_id(getattr(target, "target_id", None))


_F3_ENTITY_METADATA_OPERATIONS = frozenset(
    {
        (
            "update_entity_registry_metadata_configuration",
            "update_entity_registry_metadata_configuration",
        )
    }
)

# HAMCP-069B: one F3 identity per resource type; each binds only its own
# dormant runtime profile.
AVAILABILITY_PROFILE = "core.entity_registry_availability_operation"
EXPOSURE_PROFILE = "core.entity_assistant_exposure_operation"
_F3_ENTITY_AVAILABILITY_EXPOSURE_OPERATIONS = MappingProxyType(
    {
        (
            "update_entity_registry_availability_configuration",
            "update_entity_registry_availability_configuration",
        ): AVAILABILITY_PROFILE,
        (
            "update_entity_assistant_exposure_configuration",
            "update_entity_assistant_exposure_configuration",
        ): EXPOSURE_PROFILE,
    }
)
# operation -> (resource type, Core profile) for the 069B planner tool.
AVAILABILITY_EXPOSURE_OPERATIONS = MappingProxyType(
    {
        "disable": ("entity_registry_availability", AVAILABILITY_PROFILE),
        "enable": ("entity_registry_availability", AVAILABILITY_PROFILE),
        "expose": ("entity_assistant_exposure", EXPOSURE_PROFILE),
        "unexpose": ("entity_assistant_exposure", EXPOSURE_PROFILE),
    }
)
AVAILABILITY_EXPOSURE_TOOL = "create_entity_availability_exposure_plan"
AVAILABILITY_EXPOSURE_MAX_ENTITIES = 8

# HAMCP-155: deletion binds only its own dormant runtime profile.  The signed
# governed_configuration_operation contract never authorizes a DELETE, and the
# create/update identities never map here.
CONFIGURATION_DELETE_PROFILE = "core.configuration_delete_operation"
CONFIGURATION_DELETE_TOOL = "create_configuration_delete_plan"
CONFIGURATION_DELETE_TARGET_TYPE = "configuration_deletion"
_F3_CONFIGURATION_DELETE_OPERATIONS = frozenset(
    {
        ("delete_automation_configuration", "delete_automation_configuration"),
        ("delete_script_configuration", "delete_script_configuration"),
    }
)

# HAMCP-165: label create and edit bind only their own dormant profile;
# entity assignment children keep the signed 069A profile.
LABEL_PROFILE = "core.label_registry_operation"
LABEL_TOOL = "create_label_plan"
LABEL_RESOURCE_TYPE = "label_registry_entry"
_F3_LABEL_OPERATIONS = frozenset(
    {
        (
            "create_label_registry_entry_configuration",
            "create_label_registry_entry_configuration",
        ),
        (
            "update_label_registry_entry_configuration",
            "update_label_registry_entry_configuration",
        ),
    }
)

# HAMCP-232/145 November batch: each family binds only its own dormant
# runtime profile.  The options-flow submit and the input_select service call
# never map to the signed typed-helper or governed-configuration contracts.
HELPER_OPTIONS_PROFILE = "core.config_entry_helper_options_operation"
HELPER_OPTIONS_TOOL = "create_helper_options_plan"
HELPER_OPTIONS_RESOURCE_TYPE = "config_entry_helper_options"
_F3_HELPER_OPTIONS_OPERATIONS = frozenset(
    {
        (
            "update_config_entry_helper_options_configuration",
            "update_config_entry_helper_options_configuration",
        ),
    }
)
# HAMCP-106: the dashboard metadata update binds only its own dormant
# runtime profile; its content fingerprint uses the signed dashboard read.
DASHBOARD_METADATA_PROFILE = "core.dashboard_metadata_operation"
# HAMCP-641: the governed dashboard configuration save binds its own
# capability-checked profile in addition to the signed dashboard read it
# already used; the read profile alone never admits a save.
DASHBOARD_CONFIGURATION_OPERATION_PROFILE = (
    "core.dashboard_configuration_operation"
)
# HAMCP-710 (B10): render_template's admin-only condition test binds its own
# capability-checked profile; a plain template never requires it.
TEMPLATE_CONDITION_PROFILE = "core.template_condition"
DASHBOARD_METADATA_TOOL = "create_dashboard_metadata_plan"
DASHBOARD_METADATA_RESOURCE_TYPE = "dashboard_metadata"
_F3_DASHBOARD_METADATA_OPERATIONS = frozenset(
    {
        (
            "update_dashboard_metadata_configuration",
            "update_dashboard_metadata_configuration",
        ),
    }
)
# HAMCP-071: the scene configuration update binds only its own dormant
# runtime profile; its readback is part of that profile.
SCENE_CONFIGURATION_PROFILE = "core.scene_configuration_operation"
SCENE_CONFIGURATION_TOOL = "create_scene_configuration_plan"
SCENE_CONFIGURATION_RESOURCE_TYPE = "scene_configuration"
_F3_SCENE_CONFIGURATION_OPERATIONS = frozenset(
    {
        (
            "update_scene_configuration_configuration",
            "update_scene_configuration_configuration",
        ),
    }
)
# HAMCP-329/298: scene create and the created-object undo bind only their own
# dormant 2026.11.0 runtime-only profiles.  Automation and script creation
# identity capture uses only reads the signed delete v1 contract already
# covers, so it maps to that unchanged profile.  Scene and helper deletion
# identities exist only for created-object rollback children.
SCENE_CREATE_DELETE_PROFILE = "core.scene_create_delete_operation"
CREATED_HELPER_DELETE_PROFILE = "core.created_helper_delete_operation"
_F3_CREATED_OBJECT_CAPTURE_DELETE_V1_OPERATIONS = frozenset(
    {
        ("capture_created_automation_identity", "capture_created_automation_identity"),
        ("capture_created_script_identity", "capture_created_script_identity"),
    }
)
_F3_SCENE_CREATE_DELETE_OPERATIONS = frozenset(
    {
        (
            "create_scene_configuration_configuration",
            "create_scene_configuration_configuration",
        ),
        ("capture_created_scene_identity", "capture_created_scene_identity"),
        ("delete_created_scene_configuration", "delete_created_scene_configuration"),
    }
)
_F3_CREATED_HELPER_DELETE_OPERATIONS = frozenset(
    {
        (
            "capture_created_input_boolean_identity",
            "capture_created_input_boolean_identity",
        ),
        (
            "capture_created_input_number_identity",
            "capture_created_input_number_identity",
        ),
        ("delete_created_input_boolean", "delete_created_input_boolean"),
        ("delete_created_input_number", "delete_created_input_number"),
    }
)
# HAMCP-346: storage-collection helper settings updates bind only their own
# dormant runtime-only profile.  No create identity exists for these types.
STORAGE_HELPER_CONFIGURATION_PROFILE = (
    "core.storage_collection_helper_configuration_operation"
)
_F3_STORAGE_HELPER_CONFIGURATION_OPERATIONS = frozenset(
    {
        ("update_counter_configuration", "update_counter_configuration"),
        ("update_input_button_configuration", "update_input_button_configuration"),
        (
            "update_input_datetime_configuration",
            "update_input_datetime_configuration",
        ),
        ("update_input_select_configuration", "update_input_select_configuration"),
        ("update_input_text_configuration", "update_input_text_configuration"),
        ("update_timer_configuration", "update_timer_configuration"),
    }
)
INPUT_SELECT_PROFILE = "core.typed_input_select_option_operation"
INPUT_SELECT_TOOL = "create_input_select_option_plan"
_F3_INPUT_SELECT_OPERATIONS = frozenset(
    {("set_exact_input_select_option", "set_input_select_option")}
)
INPUT_SELECT_TARGET_TYPE = "input_select"
SCRIPT_TRACE_PROFILE = "core.script_trace_read"
SCRIPT_TRACE_TOOLS = frozenset({"list_script_traces", "get_script_trace"})
SCRIPT_TRACE_RESOURCE_TYPE = "script_trace"
# HAMCP-290: Engineering-native installed-only Marketplace inventory read.
# Runtime-only and Engineering-owned under its own name (Josh, 2026-11-08).
MARKETPLACE_PROFILE = "core.marketplace_read"
MARKETPLACE_TOOL = "get_marketplace_inventory"
MARKETPLACE_RESOURCE_TYPE = "marketplace_inventory"
# HAMCP-134: Engineering-native read-only security and effective-permission
# metadata read.  Runtime-only, Core 2026.11.0 only, dormant until signed.
# The tool's requirement and pending-admission rows land with its
# registration (application.py / capabilities.py, frozen until #418).
SECURITY_METADATA_PROFILE = "core.security_metadata_read"
SECURITY_METADATA_TOOL = "get_security_metadata"
SECURITY_METADATA_RESOURCE_TYPE = "security_metadata"
# HAMCP-231: Engineering-native Thread dataset and Matter topology read.
# Runtime-only and dormant until the owner-signed registry admits it.
THREAD_MATTER_TOPOLOGY_PROFILE = "core.thread_matter_topology_read"
THREAD_MATTER_TOPOLOGY_TOOL = "get_thread_matter_topology"
THREAD_MATTER_TOPOLOGY_RESOURCE_TYPE = "thread_matter_topology"
# HAMCP-290: reviewed ha-mcp reads Engineering retired (Josh, 2026-11-08).  The
# read gateway never exposes or dispatches these on any reviewed ha-mcp release,
# whether or not a native route is registered, and nothing aliases or falls
# back to them.  A literal tuple so scripts/codex-context.py can read it.
RETIRED_DELEGATED_READ_TOOLS: tuple[str, ...] = (
    "ha_get_hacs_info",
    # HAMCP-652 (D74, 2.16): delegated reads whose native twin is equal or
    # better.  The gateway never lists, aliases or dispatches them.  The
    # same-named native ha_config_get_yaml and ha_get_skill_guide stay.
    # ha_config_get_script was kept until 2.17 (HAMCP-687, retired below).
    # HAMCP-690 (D77, 2.17): ha_get_operation_status leaves with the held
    # read canary, its only dispatcher.  The signed policy still holds it
    # held_for_canary; Engineering never dispatches or advertises it as held.
    "ha_config_get_category",
    "ha_config_get_label",
    "ha_config_get_yaml",
    "ha_config_list_groups",
    "ha_get_automation_traces",
    "ha_get_entity",
    "ha_get_history",
    "ha_get_operation_status",
    "ha_get_skill_guide",
    "ha_get_zone",
    "ha_list_floors_areas",
    # HAMCP-730 (D10, 2.17): delegated reads whose native gap row has merged.
    # Script dependency analysis reads stored scripts through the native
    # script_config.script_dependency_reader (application.py, HAMCP-592 Q-I),
    # not through this route.  ha_config_list_dashboard_resources has no gap
    # row (HAMCP-682 closed; Q5 accepted the presentation-only loss).
    "ha_config_get_automation",
    "ha_config_get_calendar_events",
    "ha_config_get_scene",
    "ha_config_get_script",
    "ha_config_list_dashboard_resources",
    "ha_config_list_helpers",
    "ha_get_device",
    "ha_get_entity_exposure",
    "ha_get_state",
    "ha_get_todo",
    "ha_list_services",
    # HAMCP-730 (D10 eval gate): native render_template, condition included,
    # was admitted on CI Core 2026.12.2, so the delegated template read retires.
    "ha_eval_template",
    # HAMCP-730 (D10, after train 2): native get_overview returns the twin's
    # fields it withheld, except the entity rows' registry name (HAMCP-684, #720).
    "ha_get_overview",
    # HAMCP-730 (D10, after train 2): native list_config_entries filters by
    # domain or title and returns stored options opt-in (HAMCP-685/669, #718).
    "ha_get_integration",
    # HAMCP-809 (2.19.0 A2): native ha_get_app reads Supervisor's add-on list
    # directly (supervisor_api_only).  The legacy restart provider keeps its
    # own upstream read-back for plans persisted before 2.19.0 (e8).
    "ha_get_app",
)
RETIRED_DELEGATED_READS = frozenset(RETIRED_DELEGATED_READ_TOOLS)
# HAMCP-501 W6 (G1 = A): reviewed ha-mcp reads that a registered native tool
# replaces.  The read gateway still admits each one (with its own Core gate
# below) as an internal route for that native tool's fixed sub-call pages, but
# never lists, aliases or capability-records it, on any reviewed release.
# Native ha_search is registered statically in every build.
INTERNAL_ONLY_DELEGATED_READ_TOOLS: tuple[str, ...] = ("ha_search",)
INTERNAL_ONLY_DELEGATED_READS = frozenset(INTERNAL_ONLY_DELEGATED_READ_TOOLS)
# control_helper (HAMCP-311): signed-only, acquired by the typed helper value
# service itself; never an F3 plan requirement.
HELPER_VALUE_PROFILE = "core.typed_helper_value_operation"
# control_device_configuration (HAMCP-297): signed-only, acquired by the
# device-configuration service itself; never an F3 plan requirement.
DEVICE_CONFIGURATION_PROFILE = "core.device_configuration_entity_operation"

DELEGATED_CORE_REQUIREMENTS: dict[str, tuple[str, ...]] = {
    "ha_get_blueprint": ("core.basic_websocket_read",),
    "ha_manage_blueprints": ("core.basic_websocket_read",),
    # HAMCP-129 (O1): the basic profiles attest neither these exact commands
    # nor Supervisor; Engineering's allowlist projection fails closed on drift.
    "ha_get_system_health": ("core.basic_websocket_read", "core.basic_rest_read"),
    "ha_search": ("core.delegated_device_effective_area",),
}

STATIC_TOOL_CORE_REQUIREMENTS: dict[str, tuple[str, ...]] = {
    "dashboard_integrity_analysis": (
        "core.dashboard_configuration_read", "core.basic_rest_read", "core.non_device_registry_read",
    ),
    "capture_automation_baseline": (
        "core.automation_baseline_metadata_read", "core.basic_rest_read", "core.basic_websocket_read",
        "core.non_device_registry_read", "core.direct_device_registry_read", "core.automation_configuration_read",
    ),
    "get_integration_inspection": (
        "core.basic_websocket_read", "core.integration_inspection_metadata_read",
    ),
    # HAMCP-130: the basic profile does not attest backup/config/info or
    # backup/info; the allowlist projection reports drift as partial, never
    # as complete, and no other command is reachable.
    "get_backup_inventory": ("core.basic_websocket_read",),
    "get_recorder_settings": ("core.basic_rest_read", "core.basic_websocket_read"),
    "get_unregistered_entities": (
        "core.basic_rest_read", "core.basic_websocket_read", "core.non_device_registry_read",
    ),
    "get_configuration_definitions": (
        "core.basic_rest_read", "core.basic_websocket_read", "core.non_device_registry_read",
    ),
    # HAMCP-519: the input_*/list collections and config/entity_registry/list
    # (helper_settings.contracts.CORE_REQUIREMENTS; a test pins the equality).
    "get_helper_settings": ("core.basic_websocket_read", "core.non_device_registry_read"),
    # HAMCP-445/591: GET /api/states and config/entity_registry/list
    # (native_reads.contracts.SCENES.requirements; a test pins the equality).
    "list_scenes": ("core.basic_rest_read", "core.non_device_registry_read"),
    # HAMCP-591: config/label_registry/list, config/category_registry/list
    # and GET /api/states (native_reads.contracts LABELS, CATEGORIES and
    # GROUPS requirements; a test pins each equality).
    "list_labels": ("core.non_device_registry_read",),
    "list_categories": ("core.basic_websocket_read",),
    "list_groups": ("core.basic_rest_read",),
    # HAMCP-591: one <type>/list storage collection and
    # config/entity_registry/list (native_reads.contracts.HELPERS.requirements).
    "list_helpers": ("core.basic_websocket_read", "core.non_device_registry_read"),
    # HAMCP-591: lovelace/resources and lovelace/info; one entity's
    # config/entity_registry/get_entries (native_reads.contracts
    # DASHBOARD_RESOURCES and ASSISTANT_EXPOSURE requirements).
    "list_dashboard_resources": ("core.basic_websocket_read",),
    # HAMCP-683: get_entries, the admin-only homeassistant/expose_entity/list
    # (only for an entity without a registry entry), GET /api/states and the
    # area, floor, label and device registries, each once per call.
    "get_assistant_exposure": (
        "core.basic_rest_read", "core.basic_websocket_read", "core.non_device_registry_read",
        "core.direct_device_registry_read",
    ),
    # HAMCP-600/683: config/entity_registry/list, the admin-only
    # homeassistant/expose_entity/list once per call, one get_entries read
    # per 50 listed entities, GET /api/states and the area, floor, label and
    # device registries (native_reads.contracts.ASSISTANT_EXPOSURE_LIST.requirements;
    # a test pins the equality).
    "list_assistant_exposure": (
        "core.basic_rest_read", "core.basic_websocket_read", "core.non_device_registry_read",
        "core.direct_device_registry_read",
    ),
    # HAMCP-591: GET /api/states with config/entity_registry/list, and GET
    # /api/states with todo/item/list (native_reads.contracts ZONES and
    # TODO_LISTS requirements).
    "list_zones": ("core.basic_rest_read", "core.non_device_registry_read"),
    "list_todo_lists": ("core.basic_rest_read", "core.basic_websocket_read"),
    # HAMCP-645: native_reads.contracts CONFIG_ENTRIES, REPAIRS and DEAD_ENTITIES requirements.
    "list_config_entries": ("core.basic_websocket_read",),
    "list_repairs": ("core.basic_websocket_read",),
    "list_dead_entities": ("core.basic_rest_read", "core.non_device_registry_read"),
    # HAMCP-645: CONFIG_FLOWS, PERSONS, TODO_ITEMS and SCENE_CONFIG requirements.
    "list_config_flows": ("core.basic_websocket_read",),
    "list_persons": ("core.basic_websocket_read",),
    "list_themes": ("core.basic_websocket_read",),
    "get_todo_items": ("core.basic_websocket_read",),
    "get_scene_config": ("core.basic_rest_read",),
    "get_calendar_events": ("core.basic_rest_read",),
    # HAMCP-591 B4: the one bounded system_health/info subscription
    # (native_reads.contracts.SYSTEM_HEALTH.requirements).
    "get_system_health": ("core.basic_websocket_read",),
    # HAMCP-591 C8: GET /api/states, get_config, the area, entity and device
    # registries and repairs/list_issues (native_reads.contracts.OVERVIEW.requirements).
    "get_overview": (
        "core.basic_rest_read", "core.basic_websocket_read", "core.non_device_registry_read",
        "core.direct_device_registry_read",
    ),
    # HAMCP-592 PR-5: GET /api/config/script/config/<key>, script/config
    # after a 404, and one entity's config/entity_registry/get_entries (that
    # one under the tool's own enrichment lease). The script config routes are
    # unattested by the basic profiles (disclosed in the tool description).
    "get_script_config": ("core.basic_rest_read", "core.basic_websocket_read"),
    # HAMCP-225: trace/list and trace/get with domain automation only.
    "capture_automation_trace": ("core.automation_trace_read",),
    "render_template": ("core.template_semantics",),
    "list_automation_traces": ("core.automation_trace_read",),
    "get_automation_trace": ("core.automation_trace_read",),
    "check_config": ("core.configuration_validation",),
    "get_history": ("core.basic_rest_read",),
    # HAMCP-511: native GET /api/history/period, one entity per request.
    "get_history_slices": ("core.basic_rest_read",),
    # HAMCP-547: three fixed recorder WebSocket reads
    # (statistics_read.contracts.CORE_REQUIREMENTS; a test pins the equality).
    "get_statistics": ("core.basic_websocket_read",),
    # HAMCP-547: the HAMCP-511 history request or the get_statistics hour
    # rows (state_runs.contracts.CORE_REQUIREMENTS; a test pins the equality).
    "get_state_runs": ("core.basic_rest_read", "core.basic_websocket_read"),
    # HAMCP-476: GET /api/logbook and, in all mode, GET /api/states.
    "get_automation_run_counts": ("core.basic_rest_read",),
    # HAMCP-501 W6: native ha_search reads search.core_contracts.READS except
    # timer/list and counter/list (HAMCP-551, get_helper_settings only)
    # (CORE_REQUIREMENTS; a test pins the equality).  Its flow-helper
    # sub-call pages keep the delegated route's own requirement
    # (DELEGATED_CORE_REQUIREMENTS["ha_search"], G2); S1 b+ dropped the
    # automation, script and scene configuration reads.  HAMCP-537: automation
    # and script bodies come from the mounted configuration files, which take
    # no Core requirement (STATIC_TOOL_MOUNTED_SOURCES), and scenes from the
    # states and entity registry reads above.
    # HAMCP-447: a search that reads dashboards also needs
    # core.dashboard_configuration_read (static_tool_requirements).
    "ha_search": (
        "core.basic_rest_read", "core.basic_websocket_read", "core.non_device_registry_read",
        "core.direct_device_registry_read",
    ),
    "get_logbook": ("core.basic_rest_read",),
    "get_error_log": ("core.basic_websocket_read",),
    # HAMCP-692: the list also reads ``GET /api/states``.
    "list_automations": (
        "core.automation_configuration_read",
        "core.basic_rest_read",
    ),
    "get_automation_config": ("core.automation_configuration_read",),
    "list_devices": ("core.direct_device_registry_read",),
    "list_entity_registry": ("core.non_device_registry_read",),
    # HAMCP-691: the search reads ``GET /api/states``, which only
    # core.basic_rest_read declares.
    "search_entities": ("core.direct_entity_state_read", "core.basic_rest_read"),
    "get_entity": ("core.direct_entity_state_read", "core.basic_rest_read"),
    "search_services": ("core.state_service_discovery",),
    "list_services": ("core.state_service_discovery", "core.basic_websocket_read"),
    "list_areas": ("core.non_device_registry_read",),
    "list_blueprints": ("core.basic_websocket_read",),
    "list_dashboards": ("core.dashboard_configuration_read",),
    "get_dashboard_config": ("core.dashboard_configuration_read",),
    "create_helper_state_plan": ("core.dependency_helper_planning",),
    "create_change_plan": ("core.dependency_helper_planning",),
    "create_configuration_plan": ("core.dependency_helper_planning",),
    "create_entity_metadata_plan": (
        "core.dependency_helper_planning",
        "core.entity_registry_metadata_operation",
    ),
    # Narrowed per call to the one profile the operation selects.
    AVAILABILITY_EXPOSURE_TOOL: (
        "core.dependency_helper_planning",
        AVAILABILITY_PROFILE,
        EXPOSURE_PROFILE,
    ),
    CONFIGURATION_DELETE_TOOL: (
        "core.dependency_helper_planning",
        CONFIGURATION_DELETE_PROFILE,
    ),
    # Narrowed per call to LABEL_PROFILE when no entity is assigned.
    LABEL_TOOL: (
        "core.dependency_helper_planning",
        "core.entity_registry_metadata_operation",
        LABEL_PROFILE,
    ),
    # HAMCP-232/145: runtime-only, admitted only by an owner-signed registry.
    HELPER_OPTIONS_TOOL: (
        "core.dependency_helper_planning",
        HELPER_OPTIONS_PROFILE,
    ),
    INPUT_SELECT_TOOL: (
        "core.dependency_helper_planning",
        INPUT_SELECT_PROFILE,
    ),
    # HAMCP-106: runtime-only; planning also reads the content fingerprint.
    DASHBOARD_METADATA_TOOL: (
        "core.dashboard_configuration_read",
        DASHBOARD_METADATA_PROFILE,
    ),
    # HAMCP-071: runtime-only; planning reads only through this profile.
    SCENE_CONFIGURATION_TOOL: (SCENE_CONFIGURATION_PROFILE,),
    "list_script_traces": (SCRIPT_TRACE_PROFILE,),
    "get_script_trace": (SCRIPT_TRACE_PROFILE,),
    MARKETPLACE_TOOL: (MARKETPLACE_PROFILE,),
    SECURITY_METADATA_TOOL: (SECURITY_METADATA_PROFILE,),
    THREAD_MATTER_TOPOLOGY_TOOL: (THREAD_MATTER_TOPOLOGY_PROFILE,),
    "create_dashboard_update_plan": ("core.dashboard_configuration_read",),
    "create_backup_plan": ("core.basic_websocket_read",),
    "create_reload_plan": (
        "core.configuration_validation",
        "core.state_service_discovery",
    ),
    # HAMCP-644 / D22: the planning reads are the reload plan's two profiles
    # plus one ``config_entries/get_single`` on the exact entry, which
    # core.config_entry_read declares (HAMCP-695).
    "create_config_entry_reload_plan": (
        "core.configuration_validation",
        "core.state_service_discovery",
        CONFIG_ENTRY_READ_PROFILE,
    ),
    # HAMCP-809 (A2 e7): create_addon_restart_plan plans through Supervisor
    # only; see CORE_INDEPENDENT_STATIC_TOOLS.
    "create_home_assistant_restart_plan": (
        "core.basic_rest_read",
        "core.configuration_validation",
    ),
    "entity_dependency_analysis": ("core.dependency_helper_planning",),
    "automation_reliability_analysis": (
        "core.automation_trace_read",
        "core.dependency_helper_planning",
    ),
    # HAMCP-229: exactly the single tool's profiles; no new Core command.
    "automation_reliability_batch_analysis": (
        "core.automation_trace_read",
        "core.dependency_helper_planning",
    ),
    "change_impact_analysis": (
        "core.automation_trace_read",
        "core.dependency_helper_planning",
    ),
    "configuration_integrity_analysis": ("core.dependency_helper_planning",),
    "incident_correlation": ("core.dependency_helper_planning",),
    "handoff_generation": ("core.dependency_helper_planning",),
}

# Tools whose requirements depend only on whether the caller asked for a Home
# Assistant check.  ``check_ha=False`` reports local Engineering state and
# makes no Core call; every other invocation is mapped.
CONDITIONAL_CORE_STATIC_TOOLS = frozenset({"server_info", "get_server_health"})

CORE_INDEPENDENT_LOCAL_STATE = "engineering_local_state"
CORE_INDEPENDENT_SUPERVISOR_ONLY = "supervisor_api_only"
CORE_INDEPENDENT_MOUNTED_SOURCE = "mounted_read_only_source"
CORE_INDEPENDENT_DOWNSTREAM_AUTHORITY = "downstream_core_authority"
CORE_INDEPENDENCE_BASES = frozenset(
    {
        CORE_INDEPENDENT_LOCAL_STATE,
        CORE_INDEPENDENT_SUPERVISOR_ONLY,
        CORE_INDEPENDENT_MOUNTED_SOURCE,
        CORE_INDEPENDENT_DOWNSTREAM_AUTHORITY,
    }
)

# HAMCP-537 (design section 6.1, decision D-8): the Core-leased static tools
# that also read an internal mounted source, by exact tool name, with the
# source names (search.core_contracts.CONFIG_FILES).  Closed and additive; a
# test pins it.  It is not a Core-independence entry and changes no Core
# requirement: ha_search keeps its Core lease and CORE_REQUIREMENTS entry.
# HAMCP-676: list_helpers reads YAML helpers from the same mounted files
# (search.config_files.read_native_yaml_path); its lease row is unchanged.
# HAMCP-681: get_scene_config reads YAML scenes the same way; its lease row
# is unchanged. HAMCP-669: list_config_entries reads stored options from the
# same mount (native_reads.options_reader, as ha_search); its lease row is
# unchanged.
STATIC_TOOL_MOUNTED_SOURCES: Mapping[str, tuple[str, ...]] = MappingProxyType(
    {"ha_search": ("config_files",), "list_helpers": ("config_files",),
     "get_scene_config": ("config_files",), "list_config_entries": ("config_files",)}
)


@dataclass(frozen=True)
class CoreIndependence:
    """The reviewed reason a static tool acquires no gateway Core lease."""

    basis: str
    justification: str


# The closed, reviewed set of static tools that bypass gateway Core
# acquisition.  Lookup is exact-name only: no prefix, wildcard, or pattern
# matching.  A static tool absent from both this allowlist and the requirement
# map is refused by the gateway; Core independence is never implied by a
# missing entry.  Adding an entry requires a code change and a pinned-table
# test update.
CORE_INDEPENDENT_STATIC_TOOLS: Mapping[str, CoreIndependence] = MappingProxyType(
    {
        "get_core_log_history": CoreIndependence(
            CORE_INDEPENDENT_SUPERVISOR_ONLY,
            "Reads the Core journal through the fixed Supervisor API provider "
            "and must remain available while Core is down; it consumes no "
            "Core API authority.",
        ),
        "get_incident_logs": CoreIndependence(
            CORE_INDEPENDENT_DOWNSTREAM_AUTHORITY,
            "Reads the Core and own add-on journals through fixed Supervisor "
            "API routes and must stay reachable while Core is down; for the "
            "one GET /api/config time-zone read it acquires and commits its "
            "own core.basic_rest_read authority, and when that read is "
            "refused or fails no journal is read (time_zone_unavailable).",
        ),
        "ha_config_get_yaml": CoreIndependence(
            CORE_INDEPENDENT_MOUNTED_SOURCE,
            "Reads one path of configuration.yaml, with its includes and "
            "packages, from the read-only mounted homeassistant_config "
            "directory through the one confined YAML reader; it makes no Core "
            "API call and no upstream dispatch (HAMCP-642).",
        ),
        "ha_get_skill_guide": CoreIndependence(
            CORE_INDEPENDENT_LOCAL_STATE,
            "Returns text from the digest-pinned skill library shipped inside "
            "Engineering; it makes no Core API call, reads no other path and "
            "makes no upstream dispatch (HAMCP-640, D28).",
        ),
        "ha_get_app": CoreIndependence(
            CORE_INDEPENDENT_SUPERVISOR_ONLY,
            "Lists installed add-ons through GET /addons (and, on request, "
            "bounded GET /addons/<slug>/stats, or for one named add-on GET "
            "/addons/self/info and GET /addons/<slug>/info for its classified "
            "options) with the add-on's Supervisor token and must stay "
            "available while Core is down; it makes no Core API call and no "
            "upstream dispatch (HAMCP-809).",
        ),
        "create_addon_restart_plan": CoreIndependence(
            CORE_INDEPENDENT_SUPERVISOR_ONLY,
            "Plans one add-on action from fixed Supervisor add-on reads "
            "(self info, add-on info and, for options, the options "
            "validation) so a plan can be made while Core is down; it "
            "dispatches nothing, and applying the plan still needs the "
            "owner's external approval and "
            "apply_change_plan's own authority. Restart plans for the ha-mcp "
            "add-on keep the legacy restart provider's planning read "
            "(HAMCP-809 A2 e7, e8).",
        ),
        "get_blueprint": CoreIndependence(
            CORE_INDEPENDENT_MOUNTED_SOURCE,
            "Reads bounded blueprint YAML from the read-only mounted "
            "homeassistant_config directory; it makes no Core API call.",
        ),
        "list_capabilities": CoreIndependence(
            CORE_INDEPENDENT_LOCAL_STATE,
            "Returns the in-process Engineering capability catalog; it makes "
            "no Home Assistant call.",
        ),
        "get_audit_log": CoreIndependence(
            CORE_INDEPENDENT_LOCAL_STATE,
            "Reads the local Engineering audit log; it makes no Home "
            "Assistant call.",
        ),
        "list_trace_snapshots": CoreIndependence(
            CORE_INDEPENDENT_LOCAL_STATE,
            "Lists the local Engineering trace snapshot store (HAMCP-225); "
            "it makes no Home Assistant call.",
        ),
        "get_trace_snapshot": CoreIndependence(
            CORE_INDEPENDENT_LOCAL_STATE,
            "Reads one stored, already sanitized trace snapshot (HAMCP-225); "
            "it makes no Home Assistant call.",
        ),
        "set_automation_trace_watch": CoreIndependence(
            CORE_INDEPENDENT_LOCAL_STATE,
            "Changes only the local watch list (HAMCP-225); it makes no Home "
            "Assistant call. The trace watch poller acquires its own "
            "core.automation_trace_read authority per tick.",
        ),
        "compare_automation_baselines": CoreIndependence(
            CORE_INDEPENDENT_LOCAL_STATE,
            "Compares the caller's stored, digest-verified automation "
            "baselines (HAMCP-228); it makes no Home Assistant call.",
        ),
        "get_change_plan": CoreIndependence(
            CORE_INDEPENDENT_LOCAL_STATE,
            "Reads one persisted Engineering change plan; it makes no Home "
            "Assistant call.",
        ),
        "list_change_plans": CoreIndependence(
            CORE_INDEPENDENT_LOCAL_STATE,
            "Lists persisted Engineering change plans; it makes no Home "
            "Assistant call.",
        ),
        "get_execution_task": CoreIndependence(
            CORE_INDEPENDENT_LOCAL_STATE,
            "Reads one persisted Engineering execution task; it makes no Home "
            "Assistant call.",
        ),
        "inspect_governance_record": CoreIndependence(
            CORE_INDEPENDENT_LOCAL_STATE,
            "Reads metadata of one persisted Engineering plan or execution "
            "task and the local acknowledgement ledger; it makes no Home "
            "Assistant call.",
        ),
        "list_execution_tasks": CoreIndependence(
            CORE_INDEPENDENT_LOCAL_STATE,
            "Lists persisted Engineering execution tasks; it makes no Home "
            "Assistant call.",
        ),
        "cancel_execution_task": CoreIndependence(
            CORE_INDEPENDENT_LOCAL_STATE,
            "Cancels a persisted Engineering execution task and must remain "
            "available while Core is unavailable; it dispatches no Home "
            "Assistant change.",
        ),
        "approve_change_plan": CoreIndependence(
            CORE_INDEPENDENT_LOCAL_STATE,
            "Records the external approval request for a persisted plan hash; "
            "the request itself makes no Home Assistant call. The queued "
            "approval notification is delivered later by its own worker, "
            "outside this request and outside the gateway Core lease.",
        ),
        "apply_change_plan": CoreIndependence(
            CORE_INDEPENDENT_DOWNSTREAM_AUTHORITY,
            "Each governed step acquires its exact F3 Core authority "
            "(f3_requirements) immediately before dispatch; a gateway lease "
            "would not bind the per-step target.",
        ),
        "rollback_change": CoreIndependence(
            CORE_INDEPENDENT_DOWNSTREAM_AUTHORITY,
            "Rollback executes through the governed F3 path, which acquires "
            "its exact Core authority per step before dispatch.",
        ),
        "reverify_configuration_task": CoreIndependence(
            CORE_INDEPENDENT_DOWNSTREAM_AUTHORITY,
            "Read-back verification acquires its exact F3 Core authority "
            "before each observation and holds the result when unavailable.",
        ),
        "control_fan": CoreIndependence(
            CORE_INDEPENDENT_DOWNSTREAM_AUTHORITY,
            "The typed fan provider is configured with the Core runtime and "
            "acquires its own exact-target authority before dispatch.",
        ),
        "control_power": CoreIndependence(
            CORE_INDEPENDENT_DOWNSTREAM_AUTHORITY,
            "The typed power provider is configured with the Core runtime and "
            "acquires its own exact-target authority before dispatch.",
        ),
        "control_helper": CoreIndependence(
            CORE_INDEPENDENT_DOWNSTREAM_AUTHORITY,
            "The typed helper value provider is configured with the Core runtime "
            "and acquires its own signed exact-target authority before dispatch.",
        ),
        "control_device_configuration": CoreIndependence(
            CORE_INDEPENDENT_DOWNSTREAM_AUTHORITY,
            "The device-configuration provider is configured with the Core runtime "
            "and acquires its own signed exact-target authority before dispatch.",
        ),
    }
)

CORE_ROUTE_MAPPED = "mapped"
CORE_ROUTE_INDEPENDENT = "core_independent"
# A published delegated read: the upstream read gateway acquires its exact
# DELEGATED_CORE_REQUIREMENTS before dispatch and withholds it when Core
# authority is unavailable.
CORE_ROUTE_DELEGATED = "delegated"
CORE_ROUTE_UNMAPPED = "unmapped"
CORE_REQUIREMENT_UNMAPPED = "core_requirement_unmapped"
# HAMCP-276: an F3 plan created before the current Core authority generation
# cannot bind it, although its requirements are admitted again.
CORE_AUTHORITY_CHANGED_SINCE_PLAN = "core_authority_changed_since_plan"
# HAMCP-276 R1-M1: why ``CoreRuntime`` refused a lease, decided under the
# same lock and snapshot as the refusal itself.
CORE_LEASE_STALE_PLAN = "stale_plan"
CORE_LEASE_REQUIREMENTS_UNAVAILABLE = "requirements_unavailable"
CORE_LEASE_REFUSED = "lease_refused"


@dataclass(frozen=True)
class CoreLeaseDecision:
    """One Core lease decision and the authority snapshot that made it.

    ``authority`` is the granted lease or ``None``.  ``refusal`` is ``None``
    for a granted lease, else ``CORE_LEASE_STALE_PLAN`` (the plan predates
    the cutoff and its requirements are admitted),
    ``CORE_LEASE_REQUIREMENTS_UNAVAILABLE`` or ``CORE_LEASE_REFUSED``.  The
    cutoff, admission state and generation are those the decision used;
    ``None`` where a runtime does not classify its refusals.  Reporting
    reads these fields and never re-reads Core authority.
    """

    authority: Any
    refusal: str | None
    plan_current: bool | None = None
    requirements_admitted: bool | None = None
    cutoff: str | None = None
    generation: int | None = None


def _validate_static_core_routes() -> None:
    """Refuse to import an ambiguous or open Core route table."""

    empty = sorted(
        name for name, values in STATIC_TOOL_CORE_REQUIREMENTS.items()
        if not values
    )
    if empty:
        raise RuntimeError(f"Static Core requirements must be non-empty: {empty}")
    overlap = sorted(
        set(CORE_INDEPENDENT_STATIC_TOOLS)
        & (set(STATIC_TOOL_CORE_REQUIREMENTS) | CONDITIONAL_CORE_STATIC_TOOLS)
    )
    if overlap:
        raise RuntimeError(f"Core-independent tools are also mapped: {overlap}")
    for name, independence in CORE_INDEPENDENT_STATIC_TOOLS.items():
        if (
            not name
            or any(character in name for character in "*?[]")
            or independence.basis not in CORE_INDEPENDENCE_BASES
            or not independence.justification
        ):
            raise RuntimeError(f"Invalid Core-independent entry: {name!r}")


_validate_static_core_routes()


def static_tools_requiring(capability_id: str) -> tuple[str, ...]:
    """Sorted Engineering static tools whose declared requirements name it.

    HAMCP-242: a health projection over the reviewed requirement table, not
    an admission input.  A tool narrowed per call is listed under every
    profile it can require.  Delegated ha-mcp reads are not listed: their
    client-visible names depend on the admitted upstream release.
    """

    return tuple(
        sorted(
            name
            for name, values in STATIC_TOOL_CORE_REQUIREMENTS.items()
            if capability_id in values
        )
    )


def delegated_requirements(tool_name: str) -> tuple[str, ...]:
    """Return the complete compiled Core requirement set for one ha-mcp read."""

    return DELEGATED_CORE_REQUIREMENTS.get(tool_name, ())


def delegated_provider_compatibility(
    *,
    tool_name: str,
    core_version: str | None,
    adapter_version: str | None,
    probe_profile: CoreProbeProfile | None = None,
) -> tuple[bool, str | None]:
    """Bind exact reviewed Core device profiles to corrected ha-mcp adapters.

    The Core observation proves only Core's child-device/effective-area
    contract.  The independent upstream admission generation proves the
    selected binary-owned adapter.  Neither surface may manufacture the
    other's authority.
    """

    if tool_name not in DEVICE_DEPENDENT_DELEGATED_TOOLS:
        return True, None
    # No selected profile (an unobserved, revoked, denied or unreviewed Core)
    # never proves the device contract; the compiled-version table is not a
    # fallback for it (HAMCP-603 G8).
    if probe_profile is None:
        return False, "ha_mcp_child_device_contract_unproven"
    if not probe_profile.strict_device_registry:
        return True, None
    # The exact 8.5.0 and 8.6.0 adapters preserve child-device/effective-area semantics.
    # Keep the signed Core profile and its fingerprint byte-for-byte unchanged;
    # this exact provider binding is binary-owned, not new Core authority.
    if adapter_version in {"8.5.0", "8.6.0"} and probe_profile == CHILD_DEVICE_PROBE_PROFILE:
        return True, None
    if (
        adapter_version == "8.6.0"
        and core_version == "2026.10.0"
        and probe_profile == CHILD_DEVICE_NAME_PARTS_PROBE_PROFILE
    ):
        return True, None
    if adapter_version in probe_profile.delegated_device_adapters:
        return True, None
    # HAMCP-319 section 5: the exact 9.1.0 adapter receives the same
    # binary-owned binding as 8.5.0 (both strict profiles). Its device-row
    # fetch, effective-area annotation, child-row config-entry selection and
    # device builder are byte-identical to 8.5.0 apart from the enrichment
    # helpers' module; signed Core profiles and fingerprints are unchanged.
    # HAMCP-351: exact 9.1.2 leaves those files unchanged (bab615df).
    # HAMCP-371: exact 9.2.0 leaves tools_registry.py and device_enrichment.py
    # byte-identical to 9.1.2 (51e3aac7); r13-devices replays identically.
    if adapter_version in {"9.1.0", "9.1.2", "9.2.0"} and probe_profile in (
        CHILD_DEVICE_PROBE_PROFILE,
        CHILD_DEVICE_NAME_PARTS_PROBE_PROFILE,
    ):
        return True, None
    return False, "ha_mcp_child_device_contract_unproven"


def static_tool_requirements(
    tool_name: str,
    arguments: Any = None,
) -> tuple[str, ...]:
    """Return the exact Core requirements for one static tool invocation."""

    if tool_name == "server_info":
        if isinstance(arguments, dict) and arguments.get("check_ha") is False:
            return ()
        return ("core.basic_rest_read",)
    if tool_name == "get_server_health":
        if isinstance(arguments, dict) and arguments.get("check_ha") is False:
            return ()
        return ("core.basic_rest_read", "core.basic_websocket_read")

    requirements = STATIC_TOOL_CORE_REQUIREMENTS.get(tool_name, ())
    if (
        tool_name == "incident_correlation"
        and isinstance(arguments, dict)
        and isinstance(arguments.get("automation_id"), str)
        and bool(arguments["automation_id"])
    ):
        requirements = (*requirements, "core.automation_trace_read")
    elif (
        tool_name == "handoff_generation"
        and isinstance(arguments, dict)
        and isinstance(arguments.get("automation_ids"), list)
        and bool(arguments["automation_ids"])
        and arguments.get("include_incident_context") is not False
    ):
        requirements = (*requirements, "core.automation_trace_read")

    elif tool_name == AVAILABILITY_EXPOSURE_TOOL:
        operation = (
            arguments.get("operation") if isinstance(arguments, dict) else None
        )
        selected = (
            AVAILABILITY_EXPOSURE_OPERATIONS.get(operation)
            if isinstance(operation, str)
            else None
        )
        if selected is not None:
            # An unknown operation keeps both profiles; its target is refused.
            unselected = {AVAILABILITY_PROFILE, EXPOSURE_PROFILE} - {selected[1]}
            requirements = tuple(
                value for value in requirements if value not in unselected
            )

    elif (
        tool_name == SCENE_CONFIGURATION_TOOL
        and isinstance(arguments, dict)
        and arguments.get("action") == "create"
    ):
        # HAMCP-329: a scene create needs only its own dormant profile; the
        # update profile never covers a POST to an absent config id.
        requirements = (SCENE_CREATE_DELETE_PROFILE,)

    elif tool_name == LABEL_TOOL and _label_plan_assigns_nothing(arguments):
        # Only entity assignment children read the dependency snapshot and
        # use the 069A profile; an invalid request keeps the full set and
        # its target is refused.
        requirements = (LABEL_PROFILE,)

    elif (
        tool_name == "render_template"
        and isinstance(arguments, dict)
        and arguments.get("condition") is not None
    ):
        # HAMCP-710 (B10): a condition test sends test_condition, never a
        # render. Any non-null value binds the profile; a malformed one is
        # refused before anything is sent.
        requirements = (*requirements, TEMPLATE_CONDITION_PROFILE)

    elif tool_name == "list_entity_registry" and _entity_registry_lookup(arguments):
        # HAMCP-592 (A1): an exact lookup reads get_entries and the device,
        # area, floor and label registries for its enrichment. A malformed
        # lookup keeps the full set; its target is refused.
        requirements = (
            *requirements,
            "core.basic_websocket_read",
            "core.direct_device_registry_read",
        )

    elif tool_name == "list_devices" and _device_entities_read(arguments):
        # HAMCP-592 (A8): a device lookup or full detail also reads the
        # entity registry. A malformed value keeps the full set; the call
        # itself is refused.
        requirements = (*requirements, "core.non_device_registry_read")
        if (arguments.get("include_matter_diagnostics") is True
                and (arguments.get("device_id") or arguments.get("entity_id"))):
            # HAMCP-673 (D32): the opt-in reads one node over the WebSocket
            # (matter/node_diagnostics). The per-call authorizer commits and
            # revalidates the leases named here and never checks which command
            # is dispatched, so the call holds the capability it uses. An
            # opt-in without an exact lookup is refused and reads nothing.
            requirements = (*requirements, "core.basic_websocket_read")

    elif (tool_name in ("list_automation_traces", "get_automation_trace")
          and _automation_entity_form(arguments)):
        # HAMCP-592 B5: an automation entity_id is resolved to its trace
        # store id through get_entries before the trace read. A malformed
        # dotted id is refused before any read.
        requirements = (*requirements, "core.basic_websocket_read")

    elif (tool_name == "get_history" and isinstance(arguments, dict)
          and arguments.get("source") == "statistics"):
        # HAMCP-592 (A2): the statistics source reads the recorder over the
        # WebSocket, as get_statistics does; the time-zone read (/config),
        # used for metadata, stays on REST.
        requirements = (*requirements, "core.basic_websocket_read")

    elif tool_name == "ha_search":
        # HAMCP-447: the requirements of the reads the engine itself would
        # issue for these arguments, so a search that reads dashboards also
        # holds core.dashboard_configuration_read. A call the engine refuses
        # reads nothing. Imported here: the search package is not needed to
        # load this module.
        from ..search import core_contracts, engine

        try:
            call = engine.parse_call(arguments)
            reads = engine.reads_for(engine.entity_request(call), engine.config_request(call))
        except (engine.SearchError, ValueError):
            reads = ()
        requirements = (*requirements, *core_contracts.requirements_for(reads))

    return tuple(sorted(set(requirements)))


def _entity_registry_lookup(arguments: Any) -> bool:
    if not isinstance(arguments, dict):
        return False
    return arguments.get("entity_ids") is not None or arguments.get("unique_id") not in (None, "")


def _automation_entity_form(arguments: Any) -> bool:
    if not isinstance(arguments, dict):
        return False
    automation_id = arguments.get("automation_id")
    return isinstance(automation_id, str) and "." in automation_id


def _device_entities_read(arguments: Any) -> bool:
    if not isinstance(arguments, dict):
        return False
    return (
        arguments.get("device_id", "") != ""
        or arguments.get("entity_id", "") != ""
        or arguments.get("detail_level", "summary") != "summary"
    )


def _label_plan_assigns_nothing(arguments: Any) -> bool:
    operations = arguments.get("operations") if isinstance(arguments, dict) else None
    return (
        isinstance(operations, list)
        and bool(operations)
        and all(
            isinstance(item, dict) and item.get("entity_ids", []) == []
            for item in operations
        )
    )


@dataclass(frozen=True)
class StaticCoreRoute:
    """The gateway's Core admission decision for one static tool call."""

    classification: str
    requirements: tuple[str, ...] = ()


def static_tool_core_route(
    tool_name: str,
    arguments: Any = None,
) -> StaticCoreRoute:
    """Classify one static tool call as mapped, Core-independent, or unmapped.

    An unmapped tool is never treated as Core-independent; the gateway refuses
    it before any provider call.
    """

    if tool_name in CORE_INDEPENDENT_STATIC_TOOLS:
        return StaticCoreRoute(CORE_ROUTE_INDEPENDENT)
    requirements = static_tool_requirements(tool_name, arguments)
    if requirements:
        return StaticCoreRoute(CORE_ROUTE_MAPPED, requirements)
    if tool_name in CONDITIONAL_CORE_STATIC_TOOLS:
        return StaticCoreRoute(CORE_ROUTE_INDEPENDENT)
    return StaticCoreRoute(CORE_ROUTE_UNMAPPED)


# Static tools whose single runtime-only profile is refused
# ``pending_signed_registry_admission`` before the request is validated,
# before any target is bound and before any Core authority is acquired:
# tool -> (reported resource type, profile).
PENDING_ADMISSION_TOOLS: Mapping[str, tuple[str, str]] = MappingProxyType(
    {
        LABEL_TOOL: (LABEL_RESOURCE_TYPE, LABEL_PROFILE),
        CONFIGURATION_DELETE_TOOL: (
            CONFIGURATION_DELETE_TARGET_TYPE,
            CONFIGURATION_DELETE_PROFILE,
        ),
        HELPER_OPTIONS_TOOL: (HELPER_OPTIONS_RESOURCE_TYPE, HELPER_OPTIONS_PROFILE),
        INPUT_SELECT_TOOL: (INPUT_SELECT_TARGET_TYPE, INPUT_SELECT_PROFILE),
        DASHBOARD_METADATA_TOOL: (
            DASHBOARD_METADATA_RESOURCE_TYPE,
            DASHBOARD_METADATA_PROFILE,
        ),
        SCENE_CONFIGURATION_TOOL: (
            SCENE_CONFIGURATION_RESOURCE_TYPE,
            SCENE_CONFIGURATION_PROFILE,
        ),
        "list_script_traces": (SCRIPT_TRACE_RESOURCE_TYPE, SCRIPT_TRACE_PROFILE),
        "get_script_trace": (SCRIPT_TRACE_RESOURCE_TYPE, SCRIPT_TRACE_PROFILE),
        MARKETPLACE_TOOL: (MARKETPLACE_RESOURCE_TYPE, MARKETPLACE_PROFILE),
        SECURITY_METADATA_TOOL: (SECURITY_METADATA_RESOURCE_TYPE, SECURITY_METADATA_PROFILE),
        THREAD_MATTER_TOPOLOGY_TOOL: (
            THREAD_MATTER_TOPOLOGY_RESOURCE_TYPE,
            THREAD_MATTER_TOPOLOGY_PROFILE,
        ),
    }
)



def pending_admission_selection(
    tool_name: Any, arguments: Any
) -> tuple[str, str] | None:
    """The (resource type, profile) whose admission gates this exact request.

    HAMCP-329: ``create_scene_configuration_plan`` with ``action: create`` is
    gated by the separate scene create/delete profile, never by the scene
    update profile; every other request keeps its tool's one profile.
    """

    if not isinstance(tool_name, str):
        return None
    if (
        tool_name == SCENE_CONFIGURATION_TOOL
        and isinstance(arguments, dict)
        and arguments.get("action") == "create"
    ):
        return (SCENE_CONFIGURATION_RESOURCE_TYPE, SCENE_CREATE_DELETE_PROFILE)
    return PENDING_ADMISSION_TOOLS.get(tool_name)


STATIC_TARGET_INVALID_ENTITY_ID = "entity_metadata_invalid_entity_id"
STATIC_TARGET_INVALID_OPERATION = "entity_availability_exposure_invalid_operation"
STATIC_TARGET_INVALID_ENTITY_IDS = "entity_availability_exposure_invalid_entity_ids"


class StaticToolTargetRefused(ValueError):
    """A targeted static route's arguments name no valid exact target."""

    def __init__(self, reason_code: str, field: str) -> None:
        super().__init__(reason_code)
        self.reason_code = reason_code
        self.field = field


def static_tool_target(
    tool_name: str,
    arguments: Any = None,
) -> dict[str, str] | None:
    """Return the exact target a mutation-capable static route must bind.

    A mutation-capable Core profile issues a lease only for one exact target.
    The entity metadata planner binds the same target identity its F3 apply
    identity binds; every other static tool has no target.  An entity_id that
    fails the planner's own validator raises ``StaticToolTargetRefused``, so
    it never reaches Core acquisition or the MCP application.
    """

    if tool_name == AVAILABILITY_EXPOSURE_TOOL:
        return availability_exposure_target(arguments)
    if tool_name == CONFIGURATION_DELETE_TOOL:
        return configuration_delete_target(arguments)
    if tool_name == LABEL_TOOL:
        return label_plan_target(arguments)
    if tool_name == HELPER_OPTIONS_TOOL:
        return helper_options_target(arguments)
    if tool_name == INPUT_SELECT_TOOL:
        return input_select_target(arguments)
    if tool_name == DASHBOARD_METADATA_TOOL:
        return dashboard_metadata_target(arguments)
    if tool_name == SCENE_CONFIGURATION_TOOL:
        return scene_configuration_target(arguments)
    if tool_name != "create_entity_metadata_plan":
        return None
    entity_id = arguments.get("entity_id") if isinstance(arguments, dict) else None
    try:
        validate_entity_id(entity_id)
    except ValueError:
        raise StaticToolTargetRefused(
            STATIC_TARGET_INVALID_ENTITY_ID, "entity_id"
        ) from None
    return {"target_type": "entity_registry_metadata", "target_id": entity_id}


def availability_exposure_target(arguments: Any) -> dict[str, str]:
    """Bind the 069B planner lease to its exact, bounded entity set.

    The target identity is the operation's resource type and the sorted,
    comma-joined entity ids (a comma can never occur in an entity id).  Any
    shape the planner itself would refuse is refused here first.
    """

    values = arguments if isinstance(arguments, dict) else {}
    operation = values.get("operation")
    selected = (
        AVAILABILITY_EXPOSURE_OPERATIONS.get(operation)
        if isinstance(operation, str)
        else None
    )
    if selected is None:
        raise StaticToolTargetRefused(STATIC_TARGET_INVALID_OPERATION, "operation")
    entity_ids = values.get("entity_ids")
    if (
        not isinstance(entity_ids, list)
        or not 1 <= len(entity_ids) <= AVAILABILITY_EXPOSURE_MAX_ENTITIES
    ):
        raise StaticToolTargetRefused(STATIC_TARGET_INVALID_ENTITY_IDS, "entity_ids")
    for entity_id in entity_ids:
        try:
            validate_entity_id(entity_id)
        except ValueError:
            raise StaticToolTargetRefused(
                STATIC_TARGET_INVALID_ENTITY_IDS, "entity_ids"
            ) from None
    if len(set(entity_ids)) != len(entity_ids):
        raise StaticToolTargetRefused(STATIC_TARGET_INVALID_ENTITY_IDS, "entity_ids")
    return {"target_type": selected[0], "target_id": ",".join(sorted(entity_ids))}


def configuration_delete_target(arguments: Any) -> dict[str, str]:
    """Bind the 155 planner lease to its exact, bounded deletion set.

    The target identity is the sorted, comma-joined ``resource_type:target_id``
    pairs (neither a comma nor a colon can occur in a validated id).  The
    planner's own closed validator runs first, so every shape it would refuse
    is refused here with its reason.
    """

    # Imported at call time: governance composes this package at load.
    from ..governance.configuration_delete_planning import (
        ConfigurationDeleteRefusal,
        validate_request,
    )

    try:
        request = validate_request(arguments)
    except ConfigurationDeleteRefusal as refusal:
        field = refusal.details.get("field")
        raise StaticToolTargetRefused(
            refusal.reason_code,
            field if isinstance(field, str) else "deletions",
        ) from None
    return {
        "target_type": CONFIGURATION_DELETE_TARGET_TYPE,
        "target_id": request.lease_target_id,
    }


def label_plan_target(arguments: Any) -> dict[str, str]:
    """Bind the 165 planner lease to its exact, bounded label set.

    The target identity is the sorted, comma-joined label ids: the exact
    predicted Core slug for a create and the named id for an update (a comma
    never occurs in a label id).  The planner's own closed validator runs
    first, so every shape it would refuse is refused here with its reason.
    """

    # Imported at call time: governance composes this package at load.
    from ..governance.entity_metadata_planning import EntityMetadataRefusal
    from ..governance.label_registry_planning import validate_request

    try:
        request = validate_request(arguments)
    except EntityMetadataRefusal as refusal:
        field = refusal.details.get("field")
        raise StaticToolTargetRefused(
            refusal.reason_code,
            field if isinstance(field, str) else "operations",
        ) from None
    return {
        "target_type": LABEL_RESOURCE_TYPE,
        "target_id": ",".join(sorted(request.label_ids)),
    }


def helper_options_target(arguments: Any) -> dict[str, str]:
    """Bind the 232 planner lease to its exact, bounded entity set.

    The target identity is the sorted, comma-joined entity ids (a comma never
    occurs in an entity id).  The planner's own closed validator runs first,
    so every shape it would refuse is refused here with its reason.
    """

    # Imported at call time: governance composes this package at load.
    from ..governance.helper_options_planning import (
        HelperOptionsRefusal,
        validate_request,
    )

    try:
        request = validate_request(arguments)
    except HelperOptionsRefusal as refusal:
        field = refusal.details.get("field")
        raise StaticToolTargetRefused(
            refusal.reason_code,
            field if isinstance(field, str) else "changes",
        ) from None
    return {
        "target_type": HELPER_OPTIONS_RESOURCE_TYPE,
        "target_id": request.lease_target_id,
    }


def input_select_target(arguments: Any) -> dict[str, str]:
    """Bind the 145 planner lease to its one exact input_select entity."""

    # Imported at call time: governance composes this package at load.
    from ..governance.input_select_option_planning import (
        InputSelectOptionRefusal,
        validate_request,
    )

    try:
        request = validate_request(arguments)
    except InputSelectOptionRefusal as refusal:
        field = refusal.details.get("field")
        raise StaticToolTargetRefused(
            refusal.reason_code,
            field if isinstance(field, str) else "entity_id",
        ) from None
    return {
        "target_type": INPUT_SELECT_TARGET_TYPE,
        "target_id": request.lease_target_id,
    }


def dashboard_metadata_target(arguments: Any) -> dict[str, str]:
    """Bind the 106 planner lease to its one exact dashboard url_path."""

    # Imported at call time: governance composes this package at load.
    from ..governance.dashboard_metadata_planning import (
        DashboardMetadataRefusal,
        validate_request,
    )

    try:
        request = validate_request(arguments)
    except DashboardMetadataRefusal as refusal:
        field = refusal.details.get("field")
        raise StaticToolTargetRefused(
            refusal.reason_code,
            field if isinstance(field, str) else "url_path",
        ) from None
    return {
        "target_type": DASHBOARD_METADATA_RESOURCE_TYPE,
        "target_id": request.lease_target_id,
    }


def scene_configuration_target(arguments: Any) -> dict[str, str]:
    """Bind the 071 planner lease to its one exact scene config id."""

    # Imported at call time: governance composes this package at load.
    from ..governance.entity_metadata_planning import EntityMetadataRefusal
    from ..governance.scene_configuration_planning import validate_request

    try:
        request = validate_request(arguments)
    except EntityMetadataRefusal as refusal:
        field = refusal.details.get("field")
        raise StaticToolTargetRefused(
            refusal.reason_code,
            field if isinstance(field, str) else "config_id",
        ) from None
    return {
        "target_type": SCENE_CONFIGURATION_RESOURCE_TYPE,
        "target_id": request.lease_target_id,
    }


def f3_requirements(prepared: Any) -> tuple[str, ...]:
    """Map an existing typed F3 operation to its complete Core authority set."""

    raw_capability_ids = {
        value
        for value in (
            getattr(prepared, "capability_id", ""),
            getattr(prepared, "capability_identity", ""),
        )
        if isinstance(value, str) and value
    }
    capability_id = (
        next(iter(raw_capability_ids))
        if len(raw_capability_ids) == 1
        else ""
    )
    operation = str(getattr(prepared, "operation", ""))
    values = {"core.f3_mutation_verification"}
    identity = (capability_id, operation)
    if identity in _F3_DASHBOARD_OPERATIONS:
        values.add("core.dashboard_configuration_read")
        values.add(DASHBOARD_CONFIGURATION_OPERATION_PROFILE)
    elif identity in _F3_TYPED_HELPER_OPERATIONS:
        values.add("core.typed_helper_operation")
    elif identity in _F3_GOVERNED_CONFIGURATION_OPERATIONS:
        values.add("core.governed_configuration_operation")
        if identity == _F3_CONTROLLED_RELOAD and _config_entry_target(prepared):
            # HAMCP-695: the preflight and read-back of an exact config
            # entry send ``config_entries/get_single``.  A domain reload
            # sends none.
            values.add(CONFIG_ENTRY_READ_PROFILE)
    elif identity in _F3_ENTITY_AVAILABILITY_EXPOSURE_OPERATIONS:
        values.add(_F3_ENTITY_AVAILABILITY_EXPOSURE_OPERATIONS[identity])
    elif identity in _F3_CONFIGURATION_DELETE_OPERATIONS:
        # Never governed_configuration_operation: that signed evidence did not
        # cover DELETE.
        values.add(CONFIGURATION_DELETE_PROFILE)
    elif identity in _F3_LABEL_OPERATIONS:
        values.add(LABEL_PROFILE)
    elif identity in _F3_HELPER_OPTIONS_OPERATIONS:
        values.add(HELPER_OPTIONS_PROFILE)
    elif identity in _F3_INPUT_SELECT_OPERATIONS:
        values.add(INPUT_SELECT_PROFILE)
    elif identity in _F3_SCENE_CONFIGURATION_OPERATIONS:
        # Never governed_configuration_operation: that signed evidence did not
        # cover the scene configuration route.
        values.add(SCENE_CONFIGURATION_PROFILE)
    elif identity in _F3_CREATED_OBJECT_CAPTURE_DELETE_V1_OPERATIONS:
        # HAMCP-298: reads the signed delete v1 contract already covers.
        values.add(CONFIGURATION_DELETE_PROFILE)
    elif identity in _F3_SCENE_CREATE_DELETE_OPERATIONS:
        # Never the scene update profile: its DELETE stays never-sent.
        values.add(SCENE_CREATE_DELETE_PROFILE)
    elif identity in _F3_CREATED_HELPER_DELETE_OPERATIONS:
        # Never governed_configuration_operation: helper delete is new.
        values.add(CREATED_HELPER_DELETE_PROFILE)
    elif identity in _F3_STORAGE_HELPER_CONFIGURATION_OPERATIONS:
        # Never governed_configuration_operation: its signed evidence covered
        # only automation, script, input_boolean and input_number.
        values.add(STORAGE_HELPER_CONFIGURATION_PROFILE)
    elif identity in _F3_DASHBOARD_METADATA_OPERATIONS:
        # Never the signed dashboard write contract; the content fingerprint
        # readback uses the signed dashboard configuration read.
        values.add(DASHBOARD_METADATA_PROFILE)
        values.add("core.dashboard_configuration_read")
    elif identity in _F3_ENTITY_METADATA_OPERATIONS:
        # Never the signed governed_configuration_operation contract: that
        # evidence did not cover the entity registry write adapter.
        values.add("core.entity_registry_metadata_operation")
    else:
        # There is deliberately no profile for this requirement. Unknown or
        # conflicting identities therefore cannot acquire a Core route lease.
        values.add("core.unsupported_f3_operation")
    return tuple(sorted(values))


# HAMCP-155 M3 / HAMCP-165: runtime-only profiles that only an owner-signed
# registry admits.  An initial F3 apply whose plan needs one of these refuses
# before any execution-state persistence or Home Assistant request when Core
# does not currently admit it; the dispatch-time guard still applies afterwards.
F3_ENTRY_ADMISSION_PROFILES = frozenset(
    {
        AVAILABILITY_PROFILE,
        EXPOSURE_PROFILE,
        CONFIGURATION_DELETE_PROFILE,
        LABEL_PROFILE,
        HELPER_OPTIONS_PROFILE,
        INPUT_SELECT_PROFILE,
        DASHBOARD_METADATA_PROFILE,
        # HAMCP-641: the governed dashboard save; refused on entry when Core
        # does not currently admit it, before any execution state is stored.
        DASHBOARD_CONFIGURATION_OPERATION_PROFILE,
        SCENE_CONFIGURATION_PROFILE,
        # HAMCP-329/298: dormant until the combined 2.6 signing.
        SCENE_CREATE_DELETE_PROFILE,
        CREATED_HELPER_DELETE_PROFILE,
        # HAMCP-346: dormant until an owner-signed registry names it.
        STORAGE_HELPER_CONFIGURATION_PROFILE,
        # Read-only and never an F3 identity, so it never matches here; listed
        # so the entry set stays exactly "compiled minus shipped".
        SCRIPT_TRACE_PROFILE,
        # HAMCP-290: read-only, never an F3 identity; same reason as above.
        MARKETPLACE_PROFILE,
        # HAMCP-134: read-only, never an F3 identity; same reason as above.
        SECURITY_METADATA_PROFILE,
        # HAMCP-231: read-only, never an F3 identity; same reason as above.
        THREAD_MATTER_TOPOLOGY_PROFILE,
        # Direct typed tool, never an F3 identity, so it never matches here;
        # listed so the entry set stays exactly "compiled minus shipped".
        HELPER_VALUE_PROFILE,
        # HAMCP-297: direct typed tool, never an F3 identity; same reason.
        DEVICE_CONFIGURATION_PROFILE,
        # HAMCP-710: read-only condition test, never an F3 identity; same reason.
        TEMPLATE_CONDITION_PROFILE,
        # HAMCP-695: the entry check sees no target, so it never matches here;
        # an exact-entry reload's own F3 lease (f3_requirements) holds it.
        # Listed so the entry set stays exactly "compiled minus shipped".
        CONFIG_ENTRY_READ_PROFILE,
    }
)


# Operational (single-target) identities whose F3 operation differs from the
# capability id.  input_boolean is deliberately absent: its signed typed-helper
# profile is not an entry-admission profile.
_F3_OPERATIONAL_ENTRY_OPERATIONS = MappingProxyType(
    {capability: operation for capability, operation in _F3_INPUT_SELECT_OPERATIONS}
)


@dataclass(frozen=True)
class _F3Identity:
    capability_id: str
    operation: str


def f3_entry_admission_profiles(identities: Any) -> tuple[str, ...]:
    """Entry-admission profiles that these F3 capability identities need."""

    profiles: set[str] = set()
    for identity in identities:
        requirements = f3_requirements(
            _F3Identity(
                capability_id=identity,
                # HAMCP-145: an operational identity's operation differs from
                # its capability id; only the exact reviewed pair maps.
                operation=_F3_OPERATIONAL_ENTRY_OPERATIONS.get(identity, identity),
            )
        )
        profiles.update(set(requirements) & F3_ENTRY_ADMISSION_PROFILES)
    return tuple(sorted(profiles))


__all__ = [
    "CONDITIONAL_CORE_STATIC_TOOLS",
    "CORE_INDEPENDENCE_BASES",
    "CORE_INDEPENDENT_STATIC_TOOLS",
    "CORE_AUTHORITY_CHANGED_SINCE_PLAN",
    "CORE_LEASE_REFUSED",
    "CORE_LEASE_REQUIREMENTS_UNAVAILABLE",
    "CORE_LEASE_STALE_PLAN",
    "CORE_REQUIREMENT_UNMAPPED",
    "CORE_ROUTE_DELEGATED",
    "CORE_ROUTE_INDEPENDENT",
    "CORE_ROUTE_MAPPED",
    "CORE_ROUTE_UNMAPPED",
    "CoreIndependence",
    "CoreLeaseDecision",
    "DELEGATED_CORE_REQUIREMENTS",
    "DEVICE_DEPENDENT_DELEGATED_TOOLS",
    "STATIC_TOOL_CORE_REQUIREMENTS",
    "delegated_requirements",
    "delegated_provider_compatibility",
    "f3_requirements",
    "F3_ENTRY_ADMISSION_PROFILES",
    "f3_entry_admission_profiles",
    "AVAILABILITY_EXPOSURE_OPERATIONS",
    "AVAILABILITY_EXPOSURE_TOOL",
    "STATIC_TARGET_INVALID_ENTITY_ID",
    "STATIC_TARGET_INVALID_ENTITY_IDS",
    "STATIC_TARGET_INVALID_OPERATION",
    "availability_exposure_target",
    "CONFIGURATION_DELETE_PROFILE",
    "CONFIGURATION_DELETE_TARGET_TYPE",
    "CONFIGURATION_DELETE_TOOL",
    "configuration_delete_target",
    "LABEL_PROFILE",
    "LABEL_RESOURCE_TYPE",
    "LABEL_TOOL",
    "label_plan_target",
    "HELPER_OPTIONS_PROFILE",
    "HELPER_OPTIONS_RESOURCE_TYPE",
    "HELPER_OPTIONS_TOOL",
    "helper_options_target",
    "INPUT_SELECT_PROFILE",
    "INPUT_SELECT_TARGET_TYPE",
    "INPUT_SELECT_TOOL",
    "input_select_target",
    "DASHBOARD_CONFIGURATION_OPERATION_PROFILE",
    "TEMPLATE_CONDITION_PROFILE",
    "CONFIG_ENTRY_READ_PROFILE",
    "DASHBOARD_METADATA_PROFILE",
    "DASHBOARD_METADATA_RESOURCE_TYPE",
    "DASHBOARD_METADATA_TOOL",
    "dashboard_metadata_target",
    "SCENE_CONFIGURATION_PROFILE",
    "SCENE_CREATE_DELETE_PROFILE",
    "CREATED_HELPER_DELETE_PROFILE",
    "STORAGE_HELPER_CONFIGURATION_PROFILE",
    "SCENE_CONFIGURATION_RESOURCE_TYPE",
    "SCENE_CONFIGURATION_TOOL",
    "pending_admission_selection",
    "scene_configuration_target",
    "PENDING_ADMISSION_TOOLS",
    "SCRIPT_TRACE_PROFILE",
    "SCRIPT_TRACE_RESOURCE_TYPE",
    "SCRIPT_TRACE_TOOLS",
    "MARKETPLACE_PROFILE",
    "MARKETPLACE_RESOURCE_TYPE",
    "MARKETPLACE_TOOL",
    "SECURITY_METADATA_PROFILE",
    "SECURITY_METADATA_RESOURCE_TYPE",
    "SECURITY_METADATA_TOOL",
    "THREAD_MATTER_TOPOLOGY_PROFILE",
    "THREAD_MATTER_TOPOLOGY_RESOURCE_TYPE",
    "THREAD_MATTER_TOPOLOGY_TOOL",
    "RETIRED_DELEGATED_READ_TOOLS",
    "RETIRED_DELEGATED_READS",
    "INTERNAL_ONLY_DELEGATED_READ_TOOLS",
    "INTERNAL_ONLY_DELEGATED_READS",
    "StaticCoreRoute",
    "StaticToolTargetRefused",
    "static_tool_core_route",
    "static_tool_requirements",
    "static_tool_target",
    "static_tools_requiring",
]
