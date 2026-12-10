"""Tool registration and schema-preserving provider-routing boundary."""

from functools import wraps
import inspect

from mcp.types import ToolAnnotations

from . import compatibility
from .governance import GOVERNANCE_TOOLS
from .analysis import ANALYSIS_TOOLS
from .dashboard import DASHBOARD_TOOLS
from .canary import CANARY_TOOLS
from ..capabilities import CAPABILITIES
from ..mcp_sdk_compatibility import McpSdkToolRegistry
from ..providers.dispatch import CANONICAL_DISPATCHER
from ..providers.routing import CapabilityRoute, routing_for_tool

_SERVER = compatibility.mcp
_SDK_TOOLS = McpSdkToolRegistry(_SERVER)
if "get_server_health" not in _SDK_TOOLS.snapshot():
    # Register the beta-native tool explicitly on the FastMCP instance used to
    # serve tools/list. This avoids relying on capability metadata or an import
    # side effect as proof that the tool is callable.
    _SERVER.tool()(compatibility.get_server_health)

_registered = set(_SDK_TOOLS.snapshot())
_PROPOSAL_ANNOTATIONS = ToolAnnotations(
    readOnlyHint=False,
    destructiveHint=False,
    idempotentHint=False,
    openWorldHint=False,
)
_PROPOSAL_TOOLS = {
    "create_backup_plan",
    "create_reload_plan",
    "create_config_entry_reload_plan",
    "create_helper_state_plan",
    "create_entity_metadata_plan",
    "create_entity_availability_exposure_plan",
    "create_label_plan",
    "create_configuration_delete_plan",
    "create_input_select_option_plan",
    "create_helper_options_plan",
    "create_dashboard_metadata_plan",
    "create_scene_configuration_plan",
    "create_addon_restart_plan",
    "create_home_assistant_restart_plan",
    "create_change_plan",
    "create_configuration_plan",
    "create_dashboard_update_plan",
}
_TASK_READ_TOOLS = {
    "get_execution_task",
    "list_execution_tasks",
    "inspect_governance_record",
}
_TASK_READ_ANNOTATIONS = ToolAnnotations(
    readOnlyHint=True,
    destructiveHint=False,
    idempotentHint=True,
    openWorldHint=False,
)
_TASK_CANCEL_ANNOTATIONS = ToolAnnotations(
    readOnlyHint=False,
    destructiveHint=False,
    idempotentHint=True,
    openWorldHint=False,
)
for governance_tool in GOVERNANCE_TOOLS:
    if governance_tool.__name__ not in _registered:
        _SERVER.tool(
            annotations=(
                _PROPOSAL_ANNOTATIONS
                if governance_tool.__name__ in _PROPOSAL_TOOLS
                else _TASK_READ_ANNOTATIONS
                if governance_tool.__name__ in _TASK_READ_TOOLS
                else _TASK_CANCEL_ANNOTATIONS
                if governance_tool.__name__ in {"cancel_execution_task", "reverify_configuration_task"}
                else None
            )
        )(governance_tool)

_registered = set(_SDK_TOOLS.snapshot())
for analysis_tool in ANALYSIS_TOOLS:
    if analysis_tool.__name__ not in _registered:
        _SERVER.tool()(analysis_tool)

_registered = set(_SDK_TOOLS.snapshot())
_DASHBOARD_READ_ANNOTATIONS = ToolAnnotations(
    readOnlyHint=True,
    destructiveHint=False,
    idempotentHint=True,
    openWorldHint=False,
)
for dashboard_tool in DASHBOARD_TOOLS:
    if dashboard_tool.__name__ not in _registered:
        _SERVER.tool(
            annotations=_DASHBOARD_READ_ANNOTATIONS
        )(dashboard_tool)

_registered = set(_SDK_TOOLS.snapshot())
_CANARY_READ_ANNOTATIONS = ToolAnnotations(
    readOnlyHint=True,
    destructiveHint=False,
    idempotentHint=False,
    openWorldHint=False,
)
for canary_tool in CANARY_TOOLS:
    if canary_tool.__name__ not in _registered:
        _SERVER.tool(
            annotations=_CANARY_READ_ANNOTATIONS
        )(canary_tool)


from .fan import control_fan
from .power import control_power
from .helper import control_helper
from .device_configuration import control_device_configuration

if "control_fan" not in _SDK_TOOLS.snapshot():
    _SERVER.tool(annotations=ToolAnnotations(
        readOnlyHint=False, destructiveHint=True, idempotentHint=True, openWorldHint=True,
    ))(control_fan)


if "control_power" not in _SDK_TOOLS.snapshot():
    _SERVER.tool(annotations=ToolAnnotations(
        readOnlyHint=False, destructiveHint=True, idempotentHint=True, openWorldHint=True,
    ))(control_power)


if "control_helper" not in _SDK_TOOLS.snapshot():
    _SERVER.tool(annotations=ToolAnnotations(
        readOnlyHint=False, destructiveHint=True, idempotentHint=True, openWorldHint=True,
    ))(control_helper)


if "control_device_configuration" not in _SDK_TOOLS.snapshot():
    _SERVER.tool(annotations=ToolAnnotations(
        readOnlyHint=False, destructiveHint=True, idempotentHint=True, openWorldHint=True,
    ))(control_device_configuration)


def _routed_wrapper(tool_name, original):
    signature = inspect.signature(original)

    @wraps(original)
    async def routed(*args, **kwargs):
        bound = signature.bind_partial(*args, **kwargs)
        bound.apply_defaults()
        return await CANONICAL_DISPATCHER.execute(
            tool_name,
            lambda: original(*args, **kwargs),
            arguments=dict(bound.arguments),
            response_limit=compatibility.SETTINGS.response_size_limit,
        )

    return routed


# Compatibility functions were registered during module import in v1-style
# FastMCP decorators. Replace only the served canonical registrations whose
# routing policy selects a provider. functools.wraps preserves each original
# signature, so the public MCP schemas remain byte-for-byte compatible.
for capability in CAPABILITIES:
    name = capability["tool"]
    decision = routing_for_tool(name)
    if decision.route in {CapabilityRoute.ENGINEERING_NATIVE, CapabilityRoute.UNSUPPORTED}:
        continue
    existing = _SDK_TOOLS.get(name)
    if not existing:
        continue
    wrapped = _routed_wrapper(name, existing.fn)
    _SDK_TOOLS.remove_exact(name)
    _SERVER.tool(name=name)(wrapped)
    setattr(compatibility, name, wrapped)


from .core_logs import registered_tool as core_log_tool
from .incident_logs import registered_tool as incident_logs_tool
from .history_slices import registered_tool as history_slices_tool
from .automation_runs import registered_tool as automation_run_counts_tool
from .search import registered_tool as native_search_tool
from .governance import (
    registered_configuration_delete_tool,
    registered_dashboard_metadata_tool,
    registered_entity_availability_exposure_tool,
    registered_entity_metadata_tool,
    registered_helper_options_tool,
    registered_scene_configuration_tool,
    registered_input_select_option_tool,
    registered_label_plan_tool,
    registered_reverification_tool,
)

_SDK_TOOLS.replace({**_SDK_TOOLS.snapshot(), "get_core_log_history": core_log_tool(),
                    "get_incident_logs": incident_logs_tool(),
                    "get_history_slices": history_slices_tool(),
                    "get_automation_run_counts": automation_run_counts_tool(),
                    "ha_search": native_search_tool(),
                    "reverify_configuration_task": registered_reverification_tool(),
                    "create_entity_metadata_plan": registered_entity_metadata_tool(),
                    "create_entity_availability_exposure_plan": (
                        registered_entity_availability_exposure_tool()
                    ),
                    "create_label_plan": registered_label_plan_tool(),
                    "create_configuration_delete_plan": (
                        registered_configuration_delete_tool()
                    ),
                    "create_input_select_option_plan": (
                        registered_input_select_option_tool()
                    ),
                    "create_helper_options_plan": (
                        registered_helper_options_tool()
                    ),
                    "create_dashboard_metadata_plan": (
                        registered_dashboard_metadata_tool()
                    ),
                    "create_scene_configuration_plan": (
                        registered_scene_configuration_tool()
                    )})

from .audit_baseline import registered_tool as baseline_capture_tool
from .audit_baseline import registered_compare_tool as baseline_compare_tool
from .integration_inspection import registered_tool as integration_inspection_tool
from .dashboard import registered_analysis_tool
from .backup_inventory import registered_tool as backup_inventory_tool
from .recorder_settings import registered_tool as recorder_settings_tool
from .entity_reconciliation import registered_tool as entity_reconciliation_tool
from .configuration_definitions import registered_tool as configuration_definitions_tool
from .helper_settings import registered_tool as helper_settings_tool
from .script_config import registered_tool as script_config_tool
from .yaml_config import registered_tool as yaml_config_tool
from .skill_guide import registered_tool as skill_guide_tool
from .native_reads import (
    registered_assistant_exposure_list_tool, registered_assistant_exposure_tool, registered_categories_tool,
    registered_dashboard_resources_tool,
    registered_groups_tool, registered_helpers_tool, registered_labels_tool, registered_overview_tool,
    registered_scenes_tool, registered_system_health_tool, registered_todo_lists_tool, registered_zones_tool,
    registered_config_entries_tool, registered_dead_entities_tool, registered_repairs_tool,
    registered_config_flows_tool, registered_persons_tool, registered_themes_tool, registered_scene_config_tool,
    registered_todo_items_tool, registered_calendar_events_tool,
)
from .statistics_read import registered_tool as statistics_tool
from .state_runs import registered_tool as state_runs_tool
from .script_traces import registered_get_tool as script_trace_get_tool
from .script_traces import registered_list_tool as script_trace_list_tool
from .marketplace_inventory import registered_tool as marketplace_inventory_tool
from .security_metadata import registered_tool as security_metadata_tool
from .thread_matter_topology import registered_tool as thread_matter_topology_tool
from .trace_snapshots import registered_tools as trace_snapshot_tools
from .analysis import registered_reliability_batch_tool

_SDK_TOOLS.replace({**_SDK_TOOLS.snapshot(), "get_integration_inspection": integration_inspection_tool(),
                    "capture_automation_baseline": baseline_capture_tool(),
                    "compare_automation_baselines": baseline_compare_tool(),
                    "dashboard_integrity_analysis": registered_analysis_tool(),
                    "get_backup_inventory": backup_inventory_tool(),
                    "get_recorder_settings": recorder_settings_tool(),
                    "get_unregistered_entities": entity_reconciliation_tool(),
                    "get_configuration_definitions": configuration_definitions_tool(),
                    "get_helper_settings": helper_settings_tool(),
                    "list_scenes": registered_scenes_tool(),
                    "list_labels": registered_labels_tool(),
                    "list_categories": registered_categories_tool(),
                    "list_groups": registered_groups_tool(),
                    "list_helpers": registered_helpers_tool(),
                    "list_dashboard_resources": registered_dashboard_resources_tool(),
                    "get_assistant_exposure": registered_assistant_exposure_tool(),
                    "list_assistant_exposure": registered_assistant_exposure_list_tool(),
                    "list_zones": registered_zones_tool(),
                    "list_todo_lists": registered_todo_lists_tool(),
                    "list_config_entries": registered_config_entries_tool(),
                    "list_repairs": registered_repairs_tool(),
                    "list_dead_entities": registered_dead_entities_tool(),
                    "list_config_flows": registered_config_flows_tool(),
                    "list_persons": registered_persons_tool(),
                    "list_themes": registered_themes_tool(),
                    "get_todo_items": registered_todo_items_tool(),
                    "get_calendar_events": registered_calendar_events_tool(),
                    "get_scene_config": registered_scene_config_tool(),
                    "get_system_health": registered_system_health_tool(),
                    "get_overview": registered_overview_tool(),
                    "get_script_config": script_config_tool(),
                    "ha_config_get_yaml": yaml_config_tool(),
                    "ha_get_skill_guide": skill_guide_tool(),
                    "get_statistics": statistics_tool(),
                    "get_state_runs": state_runs_tool(),
                    "list_script_traces": script_trace_list_tool(),
                    "get_script_trace": script_trace_get_tool(),
                    "get_marketplace_inventory": marketplace_inventory_tool(),
                    "get_security_metadata": security_metadata_tool(),
                    "get_thread_matter_topology": thread_matter_topology_tool(),
                    # Codex M1 (PR #402): raw arguments are validated before
                    # SDK coercion; replaces the plain ANALYSIS_TOOLS entry
                    # in place, so its tools/list position is unchanged.
                    "automation_reliability_batch_analysis": registered_reliability_batch_tool(),
                    **trace_snapshot_tools()})


# Freeze the exact local catalog before any admitted upstream reads are added.
# Exact-image and readmission contracts import this one executable declaration
# rather than maintaining independent numeric copies.
ENGINEERING_STATIC_TOOL_NAMES = tuple(sorted(_SDK_TOOLS.snapshot()))
ENGINEERING_STATIC_TOOL_COUNT = len(ENGINEERING_STATIC_TOOL_NAMES)


def get_registered_server():
    return _SERVER
