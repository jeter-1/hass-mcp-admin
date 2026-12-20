"""Binary-owned Home Assistant Core capability profiles and exact authority.

The compatibility table can select only profiles and adapters compiled into the
Engineering image. Observed version strings and response shapes are evidence;
neither can create authority or widen a route.
"""

from __future__ import annotations

from typing import Any

from .models import (
    CORE_IDENTITY,
    CORE_PROTOCOL,
    CoreAuthoritySelection,
    CoreAuthoritySource,
    CoreAuthorityStatus,
    CoreCapabilityClass,
    CoreCapabilityProfile,
    fingerprint,
)


CORE_2026_9_AUTHORITY: dict[str, Any] = {
    "version": "2026.9.0",
    "tag": "refs/tags/2026.9.0",
    "tag_type": "lightweight_signed_commit",
    "source_commit": "dfb5a9e690daaf204b542896e4b595e61a11a401",
    "source_tree": "47d4178cc071773032fd6446c569dc21caf08f1e",
    "source_archive_sha256": (
        "ca6ee91306eb48f9ef237c08863744636a416fa27fb4ae3010223b22f2af9793"
    ),
    "source_commit_signature": "verified",
    "image_index_digest": (
        "sha256:372d991e58882a1d8c68c07e9aa3f3b509276e695355f73ccdb03baa70407293"
    ),
    "architecture_manifests": {
        "linux/amd64": (
            "sha256:bd39459e8d84fbbbd9a40fdccf7ab029f20d92340263b93db00887c3d5dcdaf6"
        ),
        "linux/arm64": (
            "sha256:2a7eb678f984c9983d36435c12e124f406c4eedd70fb5780d8488b1c777f0d95"
        ),
    },
    "image_version": "2026.9.0",
    "provenance": "slsa_v1_attestations_observed_for_both_manifests",
}

CORE_2026_9_1_AUTHORITY: dict[str, Any] = {
    "version": "2026.9.1",
    "tag": "refs/tags/2026.9.1",
    "tag_type": "lightweight_signed_commit",
    "source_commit": "fc034572d0216a04ed40a07154394908a594dfed",
    "source_tree": "4b2a1cd29e3d85c43d791e03eb82a17244956fec",
    "source_archive_sha256": (
        "27f657b4fbf76980f8451007116b37f09cc1226bb52c4ae6100cd46532120ff2"
    ),
    "source_commit_signature": "verified",
    "image_index_digest": (
        "sha256:612d76760b544cb40b7ba01387fdac964c59a6a550a50a4d30b4773c822d2918"
    ),
    "architecture_manifests": {
        "linux/amd64": (
            "sha256:31076d37e3b7dc9681b32d892aa4413fa866c9a90e5c8a50324b397dce415d17"
        ),
        "linux/arm64": (
            "sha256:134bdc1b5f3d32f201987966134fc6edbba0809c6d5100651b28dc653f443d39"
        ),
    },
    "image_version": "2026.9.1",
    "provenance": "slsa_v1_attestations_observed_for_both_manifests",
}

CORE_2026_9_RELEASE_AUTHORITIES: dict[str, dict[str, Any]] = {
    CORE_2026_9_AUTHORITY["version"]: CORE_2026_9_AUTHORITY,
    CORE_2026_9_1_AUTHORITY["version"]: CORE_2026_9_1_AUTHORITY,
}


SUPPORTED_CORE_RELEASES: tuple[tuple[str, str, str], ...] = (
    (
        "2026.7.2",
        "f9122fb28dd30d3833b3b313924befbc82157f97",
        "sha256:1476924357b46e80735c13e94232ba5c853cac052e9df4bb28d50fa56348097b",
    ),
    (
        "2026.8.0",
        "4a9dce13f61d03960ad5d2710e2af9fd2a78af54",
        "sha256:a21689ef0510df9760ee11bab4d6b2fef3ed5c1a29ed9c3224271597a23729eb",
    ),
    (
        "2026.8.1",
        "53998d7710b4ac280658511c24a2a3e2651f9873",
        "sha256:6340a3de3917a9b19368e767310a96dd090f6a19aca8aeadf87fd1145cec9682",
    ),
    (
        CORE_2026_9_AUTHORITY["version"],
        CORE_2026_9_AUTHORITY["source_commit"],
        CORE_2026_9_AUTHORITY["image_index_digest"],
    ),
    (
        CORE_2026_9_1_AUTHORITY["version"],
        CORE_2026_9_1_AUTHORITY["source_commit"],
        CORE_2026_9_1_AUTHORITY["image_index_digest"],
    ),
)


def _contract(
    capability_id: str,
    capability_class: CoreCapabilityClass,
    adapter_id: str,
    required_checks: tuple[str, ...],
    *,
    provider_boundary: str,
    response_contract: dict[str, Any],
    predispatch: tuple[str, ...] = (),
    fallback: str = "none",
) -> CoreCapabilityProfile:
    profile_id = capability_id.replace(".", "_") + "_v1"
    material = {
        "model": "ha-core-binary-capability-contract-v2",
        "surface": "home_assistant_core",
        "capability_id": capability_id,
        "capability_class": capability_class.value,
        "profile_id": profile_id,
        "profile_version": 1,
        "adapter_id": adapter_id,
        "required_checks": list(required_checks),
        "provider_boundary": provider_boundary,
        "response_contract": response_contract,
        "predispatch": list(predispatch),
        "fallback": fallback,
    }
    return CoreCapabilityProfile(
        capability_id=capability_id,
        capability_class=capability_class,
        profile_id=profile_id,
        profile_version=1,
        adapter_id=adapter_id,
        contract_fingerprint=fingerprint(material),
        required_checks=required_checks,
    )


# HAMCP-071 R1-M1: every Home Assistant request the scene configuration
# provider can send (config GET/POST, registry list/get, state GETs).
SCENE_CONFIGURATION_REQUESTS: tuple[str, ...] = (
    "GET /api/config/scene/config/{config_id}",
    "GET /api/states/{entity_id}",
    "POST /api/config/scene/config/{config_id}",
    "websocket config/entity_registry/get",
    "websocket config/entity_registry/list",
)


CORE_CAPABILITY_PROFILES: tuple[CoreCapabilityProfile, ...] = (
    _contract(
        "core.basic_rest_read",
        CoreCapabilityClass.BASIC_REST_READ,
        "compiled-core-rest-read-v1",
        ("rest_config_mapping", "rest_states_list", "rest_state_entity_shape"),
        provider_boundary="direct_ha_api",
        response_contract={
            "config": {"version": "nonempty_string"},
            "states": "bounded_list_of_entity_state_mappings",
        },
    ),
    _contract(
        "core.basic_websocket_read",
        CoreCapabilityClass.BASIC_WEBSOCKET_READ,
        "compiled-core-websocket-read-v1",
        (
            "websocket_auth_ok_version",
            "websocket_get_config_mapping",
            "websocket_result_envelope",
        ),
        provider_boundary="direct_ha_api",
        response_contract={
            "auth_ok": {"ha_version": "nonempty_string"},
            "get_config": {"version": "nonempty_string"},
        },
    ),
    _contract(
        "core.state_service_discovery",
        CoreCapabilityClass.STATE_SERVICE_DISCOVERY,
        "compiled-core-state-service-discovery-v1",
        ("rest_states_list", "rest_services_list", "service_domain_mapping"),
        provider_boundary="direct_ha_api",
        response_contract={
            "states": "bounded_list_of_entity_state_mappings",
            "services": "bounded_list_of_domain_service_mappings",
        },
    ),
    _contract(
        "core.non_device_registry_read",
        CoreCapabilityClass.NON_DEVICE_REGISTRY_READ,
        "compiled-core-non-device-registry-read-v1",
        (
            "websocket_area_registry_list",
            "websocket_floor_registry_list",
            "websocket_label_registry_list",
            "websocket_entity_registry_list",
        ),
        provider_boundary="direct_ha_api",
        response_contract={
            "areas": "bounded_list",
            "floors": "bounded_list",
            "labels": "bounded_list",
            "entities": "bounded_list",
        },
    ),
    _contract(
        "core.direct_device_registry_read",
        CoreCapabilityClass.DIRECT_DEVICE_REGISTRY_READ,
        "compiled-core-direct-device-registry-v1",
        (
            "websocket_device_registry_list",
            "child_device_reduced_shape",
            "parent_reference_integrity",
            "effective_area_inheritance",
        ),
        provider_boundary="direct_ha_api",
        response_contract={
            "regular_devices": "bounded_complete_device_mappings",
            "child_devices": "bounded_reduced_child_mappings",
            "effective_area": "child_then_parent_resolution",
        },
    ),
    _contract(
        "core.delegated_device_effective_area",
        CoreCapabilityClass.DELEGATED_DEVICE_EFFECTIVE_AREA,
        "compiled-core-delegated-device-effective-area-v1",
        (
            "websocket_device_registry_list",
            "child_device_reduced_shape",
            "parent_reference_integrity",
            "effective_area_inheritance",
            "core_device_semantics_for_delegation",
        ),
        provider_boundary="reviewed_ha_mcp_read_gateway_adapter",
        response_contract={
            "devices": "bounded_parent_and_effective_area_projection",
            "entities": "bounded_effective_area_projection",
        },
    ),
    _contract(
        "core.direct_entity_state_read",
        CoreCapabilityClass.DIRECT_ENTITY_STATE_READ,
        "compiled-core-direct-entity-state-read-v1",
        (
            "rest_state_entity_shape",
            "rest_state_json_types",
            "rest_state_not_found_contract",
        ),
        provider_boundary="direct_ha_api",
        response_contract={"state": "bounded_exact_entity_state_mapping"},
    ),
    _contract(
        "core.automation_configuration_read",
        CoreCapabilityClass.AUTOMATION_CONFIGURATION_READ,
        "compiled-core-automation-configuration-read-v1",
        (
            "automation_configuration_command_contract",
            "automation_configuration_mapping",
            "automation_configuration_not_found_contract",
        ),
        provider_boundary="direct_ha_api",
        response_contract={"configuration": "bounded_automation_mapping"},
    ),
    _contract(
        "core.automation_trace_read",
        CoreCapabilityClass.AUTOMATION_TRACE_READ,
        "compiled-core-automation-trace-read-v1",
        (
            "automation_trace_list_command_contract",
            "automation_trace_list_bounded_mapping_sequence",
            "automation_trace_get_command_contract",
            "automation_trace_get_not_found_contract",
        ),
        provider_boundary="direct_ha_api",
        response_contract={
            "trace_list": "bounded_list_of_trace_header_mappings",
            "trace_get": {
                "success": "bounded_trace_mapping",
                "missing": {
                    "code": "not_found",
                    "message": "The trace could not be found",
                },
            },
        },
    ),
    _contract(
        "core.dashboard_configuration_read",
        CoreCapabilityClass.DASHBOARD_CONFIGURATION_READ,
        "compiled-core-dashboard-configuration-read-v1",
        (
            "websocket_lovelace_config_get",
            "websocket_lovelace_dashboards_list",
            "dashboard_mapping_bounded",
        ),
        provider_boundary="direct_ha_api",
        response_contract={
            "dashboards": "bounded_list_of_dashboard_metadata",
            "configuration": "bounded_json_mapping",
        },
    ),
    _contract(
        "core.template_semantics",
        CoreCapabilityClass.TEMPLATE_SEMANTICS,
        "compiled-core-template-semantics-v1",
        (
            "template_source_release_supported",
            "template_registry_digest_exact",
            "jinja_runtime_digest_exact",
        ),
        provider_boundary="engineering_dependency_analysis",
        response_contract={
            "analysis": "offline_binary_owned_semantic_registry",
            "render": "existing_bounded_direct_ha_template_provider",
        },
    ),
    _contract(
        "core.configuration_validation",
        CoreCapabilityClass.CONFIGURATION_VALIDATION,
        "compiled-core-configuration-validation-v1",
        (
            "check_config_endpoint_contract",
            "check_config_result_taxonomy",
            "probatio_semantics_exact",
        ),
        provider_boundary="direct_ha_api",
        response_contract={"validation": "bounded_valid_or_errors_mapping"},
    ),
    _contract(
        "core.dependency_helper_planning",
        CoreCapabilityClass.DEPENDENCY_HELPER_PLANNING,
        "compiled-core-dependency-helper-planning-v1",
        (
            "dependency_index_contract_exact",
            "template_semantics_exact",
            "effective_area_semantics_exact",
        ),
        provider_boundary="engineering_dependency_analysis",
        response_contract={"planning": "read_only_bounded_evidence"},
    ),
    _contract(
        "core.typed_helper_operation",
        CoreCapabilityClass.TYPED_HELPER_OPERATION,
        "compiled-core-typed-helper-operation-v1",
        (
            "typed_helper_target_exact",
            "typed_helper_service_contract_exact",
            "typed_helper_readback_contract_exact",
        ),
        provider_boundary="existing_governed_helper_adapter",
        response_contract={
            "target": "exact_existing_typed_helper",
            "readback": "authoritative_exact_state",
        },
        predispatch=(
            "core_identity",
            "capability_contract",
            "target_fingerprint",
            "session_fingerprint",
            "generation",
        ),
    ),
    _contract(
        "core.f3_mutation_verification",
        CoreCapabilityClass.F3_MUTATION_VERIFICATION,
        "compiled-core-f3-mutation-verification-v1",
        (
            "f3_exact_target_readback",
            "f3_mismatch_taxonomy_exact",
            "f3_no_provider_response_only_success",
        ),
        provider_boundary="f3_operation_adapter_v1",
        response_contract={"verification": "authoritative_exact_readback"},
        predispatch=(
            "core_identity",
            "capability_contract",
            "target_fingerprint",
            "session_fingerprint",
            "generation",
        ),
    ),
    _contract(
        "core.governed_configuration_operation",
        CoreCapabilityClass.GOVERNED_CONFIGURATION_OPERATION,
        "compiled-core-governed-configuration-operation-v1",
        (
            "configuration_target_exact",
            "configuration_provider_contract_exact",
            "configuration_readback_contract_exact",
        ),
        provider_boundary="existing_governed_configuration_adapters",
        response_contract={
            "dispatch": "existing_typed_governed_provider_only",
            "readback": "authoritative_exact_configuration",
        },
        predispatch=(
            "core_identity",
            "capability_contract",
            "target_fingerprint",
            "session_fingerprint",
            "generation",
        ),
    ),
    _contract(
        "core.governance_observability",
        CoreCapabilityClass.GOVERNANCE_OBSERVABILITY,
        "compiled-core-governance-observability-v1",
        (
            "persisted_evidence_no_core_call",
            "bounded_health_projection",
            "bounded_pagination_projection",
        ),
        provider_boundary="engineering_local_persisted_evidence",
        response_contract={"projection": "bounded_local_evidence_only"},
    ),
)


# These references are deliberately separate from the original 17 profiles.
# Existing compiled releases and signed records do not acquire new write
# semantics merely because the executable learned a new capability.
CORE_TYPED_OPERATION_PROFILES = tuple(
    _contract(
        "core.typed_" + family + "_operation",
        CoreCapabilityClass.TYPED_ORDINARY_OPERATION,
        "compiled-core-single-" + family + "-v1",
        ("rest_state_entity_shape", "service_domain_mapping", "websocket_get_config_mapping"),
        provider_boundary="reviewed_ha_mcp_typed_" + family,
        response_contract={
            "domains": domains,
            "actions": actions,
            "target": "one_exact_available_entity",
            "arguments": arguments,
            "readback": readback,
            "provider": "separate_exact_compiled_ha_mcp_contract",
            "dispatch": "at_most_once_wait_false_return_response_false_verbose_false",
            "recovery": "read_only_same_core_version_no_redispatch",
        },
        predispatch=("core_identity", "capability_contract", "target_fingerprint",
                     "session_fingerprint", "generation"),
    )
    for family, domains, actions, arguments, readback in (
        ("fan", ["fan"], ["turn_on", "turn_off", "set_percentage"],
         "strict_optional_percentage_0_100_checked_feature_bits_zero_is_off",
         "exact_state_and_requested_percentage_no_quantization_substitution"),
        ("power", ["light", "switch"], ["turn_on", "turn_off"],
         "empty_service_data_integration_defaults_may_apply", "exact_on_off_state"),
        # HAMCP-311: distinct from core.typed_helper_operation, whose signed
        # semantics name the governed helper plan adapter. Dormant until an
        # owner-signed registry sequence names this profile.
        ("helper_value",
         ["counter", "input_boolean", "input_button", "input_datetime", "input_number",
          "input_select", "input_text", "timer"],
         ["cancel", "decrement", "finish", "increment", "pause", "press", "reset",
          "select_option", "set_datetime", "set_value", "start", "turn_off", "turn_on"],
         "closed_per_domain_service_allowlist_fixed_data_keys_validated_against_live_attributes",
         "exact_value_or_documented_transition_against_predispatch_baseline"),
    )
)
from ..integration_inspection.contracts import CORE_METADATA_CONTRACT

CORE_INTEGRATION_INSPECTION_PROFILES = (
    _contract(
        "core.integration_inspection_metadata_read",
        CoreCapabilityClass.INTEGRATION_INSPECTION_METADATA_READ,
        "compiled-core-alarmo-metadata-read-v1",
        ("websocket_auth_ok_version", "websocket_get_config_mapping", "websocket_result_envelope"),
        provider_boundary="direct_ha_api", response_contract=CORE_METADATA_CONTRACT,
        predispatch=("core_identity", "existing_origin_principal", "generation", "current_authority"),
    ),
)
from ..audit_baseline.capture_contracts import CORE_METADATA_CONTRACT as BASELINE_METADATA_CONTRACT

CORE_AUTOMATION_BASELINE_PROFILES = (
    _contract(
        "core.automation_baseline_metadata_read",
        CoreCapabilityClass.AUTOMATION_BASELINE_METADATA_READ,
        "compiled-core-automation-baseline-read-v1",
        ("websocket_auth_ok_version", "websocket_get_config_mapping", "websocket_result_envelope"),
        provider_boundary="direct_ha_api", response_contract=BASELINE_METADATA_CONTRACT,
        predispatch=("core_identity", "existing_origin_principal", "generation", "current_authority"),
    ),
)
# HAMCP-069A-1: a separate mutation-capable contract.  It is never part of
# CORE_CAPABILITY_PROFILES, so no signed probe fingerprint changes, and it is
# dormant until an owner-signed registry reference selects it exactly.  Label
# creation is deliberately absent until its adapter exists (069A-2).
CORE_ENTITY_METADATA_PROFILES = (
    _contract(
        "core.entity_registry_metadata_operation",
        CoreCapabilityClass.ENTITY_REGISTRY_METADATA_OPERATION,
        "compiled-core-entity-registry-metadata-operation-v1",
        (
            "websocket_entity_registry_get",
            "websocket_entity_registry_update_closed_fields",
            "websocket_label_registry_list",
            "websocket_area_registry_list",
            "websocket_category_registry_list_scoped",
            "entity_registry_readback_exact",
        ),
        provider_boundary="direct_ha_api",
        response_contract={
            "target": "one_exact_existing_entity_registry_entry",
            "fields": [
                "aliases", "area_id", "categories", "hidden_by", "icon",
                "labels", "name",
            ],
            "dispatch": "at_most_once_entity_registry_update",
            "readback": "authoritative_exact_entity_registry_entry",
            "recovery": "read_only_no_redispatch",
        },
        predispatch=("core_identity", "capability_contract", "target_fingerprint",
                     "session_fingerprint", "generation"),
    ),
)
# HAMCP-069B: two further runtime-only mutation contracts.  Like 069A they are
# never part of CORE_CAPABILITY_PROFILES and stay dormant until an owner-signed
# registry reference (planned sequence 13) selects each one exactly.  Each
# profile names every read its gateway sends (HAMCP-222 OD-5): the enable
# disclosure counts the config entry's other entities through
# ``config/entity_registry/list``, and the exposure disclosure reads the
# assistant's "expose new entities" setting (never written).
CORE_ENTITY_AVAILABILITY_EXPOSURE_PROFILES = (
    _contract(
        "core.entity_registry_availability_operation",
        CoreCapabilityClass.ENTITY_REGISTRY_AVAILABILITY_OPERATION,
        "compiled-core-entity-registry-availability-operation-v1",
        (
            "websocket_entity_registry_get",
            "websocket_entity_registry_update_disabled_by_user_or_null",
            "websocket_config_entries_get_single",
            "websocket_entity_registry_list",
            "entity_registry_readback_exact",
        ),
        provider_boundary="direct_ha_api",
        response_contract={
            "target": "bounded_exact_existing_entity_registry_entries",
            "fields": ["disabled_by"],
            "values": ["user", None],
            "dispatch": "at_most_once_entity_registry_update_per_entity",
            "readback": "authoritative_exact_entity_registry_entry",
            "recovery": "read_only_no_redispatch",
        },
        predispatch=("core_identity", "capability_contract", "target_fingerprint",
                     "session_fingerprint", "generation"),
    ),
    _contract(
        "core.entity_assistant_exposure_operation",
        CoreCapabilityClass.ENTITY_ASSISTANT_EXPOSURE_OPERATION,
        "compiled-core-entity-assistant-exposure-operation-v1",
        (
            "websocket_entity_registry_get",
            "websocket_expose_entity_single_assistant_single_entity",
            "websocket_expose_new_entities_get",
            "entity_registry_options_readback_exact",
        ),
        provider_boundary="direct_ha_api",
        response_contract={
            "target": "bounded_exact_existing_entity_registry_entries",
            "fields": ["options.<assistant>.should_expose"],
            "assistants": ["cloud.google_assistant", "conversation"],
            "dispatch": "at_most_once_expose_entity_per_entity",
            "readback": "authoritative_exact_entity_registry_options",
            "recovery": "read_only_no_redispatch",
        },
        predispatch=("core_identity", "capability_contract", "target_fingerprint",
                     "session_fingerprint", "generation"),
    ),
)
# HAMCP-165: the label registry create/update contract.  Like 069A/069B it is
# runtime-only and stays dormant until an owner-signed registry reference
# (planned sequence 13) selects it exactly.  ``delete`` is never sent.
CORE_LABEL_REGISTRY_PROFILES = (
    _contract(
        "core.label_registry_operation",
        CoreCapabilityClass.LABEL_REGISTRY_OPERATION,
        "compiled-core-label-registry-operation-v1",
        (
            "websocket_label_registry_list",
            "websocket_label_registry_create_single",
            "websocket_label_registry_update_single",
            "label_registry_readback_exact",
        ),
        provider_boundary="direct_ha_api",
        response_contract={
            "target": "bounded_exact_label_registry_entries",
            "fields": ["name", "color", "icon", "description"],
            "label_id": "exact_core_slug_of_name_no_suffix",
            "dispatch": "at_most_once_label_create_or_update_per_label",
            "never_sent": ["config/label_registry/delete"],
            "readback": "authoritative_exact_label_registry_entry",
            "recovery": "read_only_no_redispatch",
        },
        predispatch=("core_identity", "capability_contract", "target_fingerprint",
                     "session_fingerprint", "generation"),
    ),
)
# HAMCP-155: a runtime-only deletion contract for automation and script
# configuration.  Like 069A/069B it is never part of CORE_CAPABILITY_PROFILES,
# so no signed probe fingerprint changes, and it stays dormant until an
# owner-signed registry reference (planned sequence 13) selects it exactly.
# The generic governed_configuration_operation contract never covers DELETE.
CORE_CONFIGURATION_DELETE_PROFILES = (
    _contract(
        "core.configuration_delete_operation",
        CoreCapabilityClass.CONFIGURATION_DELETE_OPERATION,
        "compiled-core-configuration-delete-operation-v1",
        (
            "rest_config_automation_script_get",
            "rest_config_automation_script_delete_no_body",
            "websocket_entity_registry_list",
            "rest_entity_state_get",
            "config_registry_state_absence_readback",
        ),
        provider_boundary="direct_ha_api",
        response_contract={
            "target": "one_exact_existing_automation_or_script_configuration",
            "resource_types": ["automation", "script"],
            "dispatch": "at_most_once_config_delete_no_body",
            "absent_target": "400_resource_not_found_no_write",
            "readback": "config_404_registry_entry_absent_state_absent",
            "recovery": "read_only_no_redispatch",
        },
        predispatch=("core_identity", "capability_contract", "target_fingerprint",
                     "session_fingerprint", "generation"),
    ),
)
# HAMCP-232/HAMCP-145/script traces (November batch): three runtime-only
# contracts.  Like 069A/069B/165/155 they are never part of
# CORE_CAPABILITY_PROFILES, so no signed probe fingerprint changes, and each
# stays dormant until an owner-signed registry reference (planned sequence
# 15) selects it exactly.  Every read and the one write each gateway sends
# are named; everything in ``never_sent`` is refused before I/O.
CORE_NOVEMBER_BATCH_PROFILES = (
    _contract(
        "core.config_entry_helper_options_operation",
        CoreCapabilityClass.CONFIG_ENTRY_HELPER_OPTIONS_OPERATION,
        "compiled-core-config-entry-helper-options-operation-v1",
        (
            "websocket_entity_registry_get",
            "websocket_entity_registry_list",
            "websocket_config_entries_get_single",
            "rest_options_flow_start_exact_entry",
            "rest_options_flow_abort_exact_flow",
            "rest_options_flow_submit_single_step",
            "rest_entity_state_get",
            "options_flow_suggested_value_readback_exact",
        ),
        provider_boundary="direct_ha_api",
        response_contract={
            "target": "bounded_exact_existing_config_entry_helpers",
            "domains": ["filter", "statistics", "template"],
            "template_types": ["binary_sensor", "sensor"],
            "fields": "closed_per_type_allowlist_pinned_fields_equal_baseline",
            # Review 1 H3: Core replaces the options with the submitted dict.
            "submit": "complete_intended_set_baseline_plus_approved_changes_at_create_and_apply",
            "baseline": "options_flow_open_read_suggested_values_then_abort",
            # Review 1 H2: no exit, a cancelled caller included, leaves a flow open.
            "flow_release": "held_flow_bounded_abort_on_every_exit_404_gone_lost_open_disclosed",
            "dispatch": "at_most_once_options_flow_step_submit_per_config_entry",
            "never_sent": [
                "rest_config_entries_flow_start",
                "rest_config_entries_entry_delete",
                "rest_config_entries_entry_reload",
                "websocket_config_entries_update",
                "websocket_config_entries_disable",
                "websocket_config_entries_subentries",
                "websocket_call_service",
            ],
            "readback": "options_flow_suggested_values_and_modified_at_exact",
            "concurrency": "no_core_compare_and_swap_residual_window_disclosed",
            "recovery": "read_only_no_redispatch",
        },
        predispatch=("core_identity", "capability_contract", "target_fingerprint",
                     "session_fingerprint", "generation"),
    ),
    _contract(
        "core.typed_input_select_option_operation",
        CoreCapabilityClass.TYPED_INPUT_SELECT_OPTION_OPERATION,
        "compiled-core-typed-input-select-option-operation-v1",
        (
            "rest_entity_state_get",
            "websocket_call_service_input_select_select_option_single",
            "input_select_state_readback_exact",
        ),
        provider_boundary="direct_ha_api",
        response_contract={
            "target": "one_exact_existing_input_select",
            "domain": "input_select",
            "service": "select_option",
            "arguments": "option_exact_case_sensitive_member_of_current_options",
            "dispatch": "at_most_once_call_service_input_select_select_option",
            "never_sent": [
                "input_select.reload",
                "input_select.select_first",
                "input_select.select_last",
                "input_select.select_next",
                "input_select.select_previous",
                "input_select.set_options",
            ],
            "readback": "authoritative_exact_state",
            "recovery": "read_only_no_redispatch",
        },
        predispatch=("core_identity", "capability_contract", "target_fingerprint",
                     "session_fingerprint", "generation"),
    ),
    _contract(
        "core.script_trace_read",
        CoreCapabilityClass.SCRIPT_TRACE_READ,
        "compiled-core-script-trace-read-v1",
        (
            "script_trace_list_command_contract",
            "script_trace_list_bounded_mapping_sequence",
            "script_trace_get_command_contract",
            "script_trace_get_not_found_contract",
        ),
        provider_boundary="direct_ha_api",
        response_contract={
            "domain": "script",
            "trace_list": "bounded_list_of_trace_header_mappings",
            "trace_get": {
                "success": "bounded_trace_mapping",
                "missing": {
                    "code": "not_found",
                    "message": "The trace could not be found",
                },
            },
            # Review 1 H1: the one HAMCP-225 trace exit, no screen of its own.
            "sanitization": "hamcp225_trace_exit_shared_credential_screen_then_strict_sanitizer_truncation_last",
            "item_id": "always_exact_script_key_never_list_all",
            "never_sent": [
                "trace/contexts",
                "trace/debug/breakpoint/clear",
                "trace/debug/breakpoint/list",
                "trace/debug/breakpoint/set",
                "trace/debug/breakpoint/subscribe",
                "trace/debug/continue",
                "trace/debug/step",
                "trace/debug/stop",
            ],
            "write": "none",
        },
    ),
    # HAMCP-106 Part 2: governed storage-dashboard metadata.  Josh
    # 2026-10-30: Engineering-native direct Core provider, built inactive and
    # signed with the November batch.  The one write is
    # ``lovelace/dashboards/update`` by ``dashboard_id`` carrying only the
    # requested fields; ``lovelace/dashboards/list`` is the authoritative
    # metadata readback.  Dashboard content is never written; its fingerprint
    # comes from the existing admitted ``get_dashboard_config`` read.
    _contract(
        "core.dashboard_metadata_operation",
        CoreCapabilityClass.DASHBOARD_METADATA_OPERATION,
        "compiled-core-dashboard-metadata-operation-v1",
        (
            "websocket_lovelace_dashboards_list",
            "websocket_lovelace_dashboards_update_by_id",
            "dashboards_list_metadata_readback_exact",
        ),
        provider_boundary="direct_ha_api",
        response_contract={
            "target": "one_exact_existing_storage_dashboard_by_id_not_lovelace",
            "commands": {
                "read": "lovelace/dashboards/list",
                "write": "lovelace/dashboards/update",
            },
            "arguments": {
                "dashboard_id": "exact_id_of_the_one_listed_row_matching_url_path",
                "fields": ["icon", "require_admin", "show_in_sidebar", "title"],
                "title": "non_empty_string_max_255_exact_no_trim",
                "icon": "prefix_colon_name_max_64_or_null_clears",
                "show_in_sidebar": "boolean",
                "require_admin": "boolean",
                "unrequested_fields": "never_sent",
            },
            "dispatch": "at_most_once_lovelace_dashboards_update_per_dashboard",
            "never_sent": [
                "frontend/set_user_data",
                "frontend/update_panel",
                "lovelace/config/delete",
                "lovelace/config/save",
                "lovelace/dashboards/create",
                "lovelace/dashboards/delete",
                "lovelace/resources/create",
                "lovelace/resources/delete",
                "lovelace/resources/update",
            ],
            "readback": "dashboards_list_row_exact_requested_and_unrequested_plus_content_fingerprint_unchanged",
            "content_fingerprint": "existing_admitted_get_dashboard_config_engineering_config_hash",
            "concurrency": "no_core_compare_and_swap_residual_window_disclosed",
            "recovery": "read_only_no_redispatch",
        },
        predispatch=("core_identity", "capability_contract", "target_fingerprint",
                     "session_fingerprint", "generation"),
    ),
    # HAMCP-641: governed storage-dashboard configuration save.  Admitted by
    # verified capability checks (ADR-025), never by an exact Core version
    # pin.  The one write is ``lovelace/config/save`` carrying exactly
    # ``type``, ``url_path`` and a dict ``config`` for one existing storage
    # dashboard; Core takes no expected hash, so the exact ``lovelace/config``
    # read-back is the safeguard; rollback is unavailable (the adapter
    # prepares none), so recovery is exact read-back only.  The default
    # dashboard, YAML dashboards and every other lovelace command stay
    # never-sent.
    _contract(
        "core.dashboard_configuration_operation",
        CoreCapabilityClass.DASHBOARD_CONFIGURATION_OPERATION,
        "compiled-core-dashboard-configuration-operation-v1",
        (
            "websocket_lovelace_dashboards_list",
            "websocket_lovelace_config_read",
            "websocket_lovelace_config_save_by_url_path",
            "lovelace_config_readback_exact",
        ),
        provider_boundary="direct_ha_api",
        response_contract={
            "target": "one_exact_existing_storage_dashboard_by_url_path_not_default",
            "commands": {
                "read": "lovelace/config",
                "inventory": "lovelace/dashboards/list",
                "write": "lovelace/config/save",
            },
            "arguments": {
                "fields": ["config", "type", "url_path"],
                "config": "json_object_never_string_exact_approved_result",
                "url_path": "exact_canonical_url_path_of_one_listed_storage_row",
                "default_dashboard": "never_updatable_no_url_path_key_sent",
                "unrequested_fields": "never_sent",
            },
            "dispatch": "at_most_once_lovelace_config_save_per_approved_plan_step",
            "reply": "none_is_not_proof_only_exact_readback_verifies",
            "errors": [
                "config_not_found",
                "error",
                "invalid_format",
                "unauthorized",
            ],
            "never_sent": [
                "frontend/set_user_data",
                "frontend/update_panel",
                "lovelace/config/delete",
                "lovelace/dashboards/create",
                "lovelace/dashboards/delete",
                "lovelace/dashboards/update",
                "lovelace/resources/create",
                "lovelace/resources/delete",
                "lovelace/resources/update",
            ],
            "readback": "lovelace_config_exact_engineering_config_hash_equals_intended",
            "size_limit": "raw_and_result_55000_bytes_named_refusal",
            "secret_guards": "layer1_key_shape_and_layer2_known_value_on_raw_preread",
            "concurrency": "no_core_compare_and_swap_residual_window_disclosed",
            "recovery": "exact_readback_only_rollback_unavailable_never_retried",
        },
        predispatch=("core_identity", "capability_contract", "target_fingerprint",
                     "session_fingerprint", "generation"),
    ),
    # HAMCP-071 Part 2: governed edit of one existing UI-managed scene.  Josh
    # 2026-10-30: Engineering-native direct Core provider, built inactive and
    # signed with the November batch.  The one write is the scene config POST
    # for the exact config id carrying the full proposed configuration without
    # ``id``; the config GET plus the entity registry identity are the
    # authoritative readback.  Option C (Josh 2026-10-31): Engineering
    # verifies the saved scene and its registry identity; it does not verify
    # the scene Home Assistant has loaded.  Saving never activates the scene.
    # R1-M1 / D2: every Home Assistant request the provider can send is
    # declared (``SCENE_CONFIGURATION_REQUESTS``); consumer disclosure reads
    # only the already-built dependency index and never refreshes it.
    _contract(
        "core.scene_configuration_operation",
        CoreCapabilityClass.SCENE_CONFIGURATION_OPERATION,
        "compiled-core-scene-configuration-operation-v1",
        (
            "rest_scene_config_get_by_config_id",
            "rest_scene_config_post_by_config_id",
            "rest_state_get_by_entity_id",
            "websocket_entity_registry_list_and_get",
            "scene_config_and_registry_identity_readback_exact",
            "scene_loaded_state_not_verified_disclosed",
        ),
        provider_boundary="direct_ha_api",
        response_contract={
            "target": (
                "one_exact_existing_ui_managed_scene_by_config_id_with_"
                "homeassistant_registry_entry"
            ),
            "requests": list(SCENE_CONFIGURATION_REQUESTS),
            "routes": {
                "read": "GET /api/config/scene/config/{config_id}",
                "write": "POST /api/config/scene/config/{config_id}",
                "state": "GET /api/states/{entity_id}",
            },
            "commands": {
                "read": [
                    "config/entity_registry/get",
                    "config/entity_registry/list",
                ],
            },
            "state_reads": [
                "member_device_class_when_the_registry_has_none",
                "member_existence_when_unregistered",
            ],
            "consumer_disclosure": (
                "current_cached_dependency_index_snapshot_only_never_built_or_"
                "refreshed_gap_disclosed_when_not_current"
            ),
            "arguments": {
                "config_id": "exact_config_id_matching_the_registry_unique_id",
                "fields": ["entities", "icon", "name"],
                "name": "non_empty_string_max_255_exact_no_trim",
                "icon": "prefix_colon_name_max_64_or_null_removes",
                "entities": (
                    "merge_patch_of_existing_entity_ids_to_bounded_snapshots_"
                    "with_state"
                ),
                "body": "full_proposed_configuration_without_id",
                "unrequested_fields": "sent_exactly_as_stored",
            },
            "dispatch": (
                "at_most_once_scene_config_post_per_scene_under_one_f3_write_"
                "permit_bound_to_plan_target_command_and_dispatch_intent"
            ),
            "never_sent": [
                "DELETE /api/config/scene/config/{config_id}",
                "scene.apply",
                "scene.create",
                "scene.delete",
                "scene.reload",
                "scene.turn_on",
            ],
            "side_effect": "core_post_write_hook_reloads_all_ui_scenes",
            "readback": (
                "stored_config_exact_type_exact_plus_registry_identity_"
                "unchanged"
            ),
            "verification_scope": "stored_configuration_and_registry_identity",
            "loaded_state": "not_verified",
            "concurrency": (
                "no_core_compare_and_swap_upsert_concurrent_edit_overwritten_"
                "undetected_concurrent_delete_recreated_disclosed"
            ),
            "recovery": "read_only_no_redispatch",
        },
        predispatch=("core_identity", "capability_contract", "target_fingerprint",
                     "session_fingerprint", "generation"),
    ),
)
# HAMCP-231 (Release 2.6.0): Thread dataset and Matter topology read, A1 + A2
# only (docs/HAMCP_231_THREAD_MATTER_TOPOLOGY_INVESTIGATION.md, sections 5.1
# and 7).  Core 2026.11.0 (74cf5a49) registers ``thread/list_datasets`` in
# ``components/thread/websocket_api.py:152-182`` from ``async_setup`` and
# ``matter/network_topology`` in ``components/matter/api.py:384-404`` from
# ``async_setup_entry``; both are ``require_admin``.  ``refresh`` is the
# literal ``false`` and never a caller value.  Runtime-only and dormant until
# the owner-signed registry admits it; nothing here is signed.
CORE_THREAD_MATTER_TOPOLOGY_PROFILES = (
    _contract(
        "core.thread_matter_topology_read",
        CoreCapabilityClass.THREAD_MATTER_TOPOLOGY_READ,
        "compiled-core-thread-matter-topology-read-v1",
        (
            "thread_list_datasets_command_contract",
            "matter_network_topology_command_contract",
            "matter_network_topology_refresh_false_contract",
            "matter_network_topology_schema_13_not_supported_contract",
            "unknown_command_error_code_contract",
        ),
        provider_boundary="direct_ha_api",
        response_contract={
            "commands": ["thread/list_datasets", "matter/network_topology"],
            "payloads": {
                "thread/list_datasets": {"type": "thread/list_datasets"},
                "matter/network_topology": {"type": "matter/network_topology", "refresh": False},
            },
            "refresh": "literal_false_never_caller_supplied",
            "max_commands": 2,
            "connection": "one_authenticated_websocket_no_retry_no_redirect_no_subscription",
            "principal_origin": "existing_configured_authenticated_origin_only",
            "projection": {
                "datasets": ["dataset_id", "network_name", "extended_pan_id", "pan_id", "channel",
                             "preferred", "source", "created",
                             "preferred_border_agent_ref", "preferred_extended_address_ref"],
                "nodes": ["id", "kind", "network_type", "role", "available", "is_bridge", "rloc16",
                          "ext_pan_id", "network_name_thread_only", "vendor_name", "model_name",
                          "node_id", "ha_device_id_nullable", "identity",
                          "border_router_mdns_last_seen"],
                "connections": ["source", "target", "network", "strength", "source_to_target",
                                "target_to_source", "via_route_table", "path_cost"],
                "topology": ["graph_assembled_at", "observation_age_unknown", "coverage"],
                "unknown_fields": "dropped_positive_allowlist",
            },
            "identifier_policy": {
                "id": "opaque_per_response_v1",
                "graph_ids": "counter_g_k_upstream_order_before_truncation",
                "unresolved_connection": "dropped_and_counted",
                "extended_address": "shared_alias_g_k_or_x_k_never_raw",
                "border_agent_id": "alias_b_k_never_raw",
                "bssid_ssid_host_name_ext_address": "dropped",
                "network_name": "thread_nodes_only_else_withheld",
                "aliases": "counters_not_hashes_not_stable_across_calls",
                "scope": "output_audit_logs_errors",
                "kept_network_level": ["ext_pan_id", "extended_pan_id", "pan_id", "channel",
                                       "thread_network_name", "rloc16", "node_id", "ha_device_id"],
            },
            "secret_keys": {"match": ["tlv", "networkkey", "pskc", "pskd"],
                            "normalization": "lowercase_alphanumeric_any_depth",
                            "action": "whole_section_refused"},
            "upstream_activity": {"datasets": ["cached_graph"],
                                  "topology": ["cached_graph", "may_start_br_discovery"]},
            "caps": {"datasets": 16, "nodes": 200, "connections": 800},
            "bounds": {"frame_bytes": 8388608, "auth_bytes": 65536, "max_frames": 4,
                       "max_upstream_datasets": 256, "max_upstream_nodes": 4096,
                       "max_upstream_connections": 16384, "max_seconds": 30},
            "sanitization": "shared_untrusted_data_sanitizer_truncation_last",
            "reasons": ["thread_not_loaded", "matter_not_loaded", "matter_server_schema_below_13",
                        "core_authority_refused", "malformed_upstream_response",
                        "upstream_response_too_large", "upstream_command_failed",
                        "transport_unavailable", "timeout"],
            "partial": "per_section_status_no_fallback_upstream_text_never_echoed",
            "never_sent": [
                "matter/commission",
                "matter/commission_on_network",
                "matter/interview_node",
                "matter/node_diagnostics",
                "matter/open_commissioning_window",
                "matter/ping_node",
                "matter/remove_matter_fabric",
                "matter/set_thread",
                "matter/set_wifi_credentials",
                "matter/subscribe_network_topology",
                "otbr/create_network",
                "otbr/info",
                "otbr/set_channel",
                "otbr/set_network",
                "thread/add_dataset_tlv",
                "thread/delete_dataset",
                "thread/discover_routers",
                "thread/get_dataset_tlv",
                "thread/set_preferred_border_agent",
                "thread/set_preferred_dataset",
            ],
            "write": "none",
        },
    ),
)
# HAMCP-290 (Release 2.5.0): installed-only Marketplace inventory read.
# Core 2026.11.0 (74cf5a49) registers ``marketplace/repositories/list`` in
# ``components/marketplace/websocket/repositories.py:62-89`` (admin, optional
# categories, no paging) and returns installed and uninstalled repositories.
# The one reviewed fallback is ``hacs/repositories/list`` on the same
# connection, and only on an exact ``unknown_command`` error code (HAMCP-319
# Option B).  Runtime-only: signed in owner-signed registry sequence 18 for
# Core 2026.11.0 only; the signature lives in the registry, not here.
CORE_MARKETPLACE_PROFILES = (
    _contract(
        "core.marketplace_read",
        CoreCapabilityClass.MARKETPLACE_INVENTORY_READ,
        "compiled-core-marketplace-read-v1",
        (
            "marketplace_repositories_list_command_contract",
            "marketplace_repositories_list_bounded_mapping_sequence",
            "marketplace_not_loaded_error_contract",
            "unknown_command_error_code_contract",
            "hacs_repositories_list_command_contract",
        ),
        provider_boundary="direct_ha_api",
        response_contract={
            "commands": ["marketplace/repositories/list", "hacs/repositories/list"],
            "payloads": "constant_type_only_no_argument_ever_forwarded",
            "max_commands": 2,
            "fallback_trigger": {"error.code": "unknown_command", "message_text": "ignored"},
            "store": "bounded_list_of_repository_mappings_whole_store_fail_closed",
            "projection": "installed_only_fixed_ten_fields",
            "sanitization": "shared_untrusted_data_sanitizer_truncation_last",
            "query": "matched_over_sanitized_text_only",
            "pagination": "engineering_side_offset_limit_sorted_full_name_id",
            "bounds": {"frame_bytes": 8388608, "auth_bytes": 65536, "max_frames": 4,
                       "max_records": 20000, "max_seconds": 30},
            "never_sent": [
                "marketplace/critical/acknowledge",
                "marketplace/github/connect",
                "marketplace/repositories/add",
                "marketplace/repositories/clear_new",
                "marketplace/repositories/detect",
                "marketplace/repositories/remove",
                "marketplace/repository/beta",
                "marketplace/repository/ignore",
                "marketplace/repository/install",
                "marketplace/repository/refresh",
                "marketplace/repository/uninstall",
                "marketplace/repository/version",
                "marketplace/subscribe",
                "marketplace/warning/accept",
                "hacs/repositories/add",
                "hacs/repositories/clear_new",
                "hacs/repositories/remove",
            ],
            "write": "none",
        },
        fallback="hacs_repositories_list_on_exact_unknown_command",
    ),
)
# HAMCP-134 (design docs/HAMCP_134_SECURITY_METADATA_FEASIBILITY.md, #392):
# one read-only security and effective-permission metadata read.  Each
# admitted command is sent at most once with a constant payload; the
# ``assistant`` value is fixed to Core's KNOWN_ASSISTANTS.  The section 6
# list is ``never_sent``.  Runtime-only and Core 2026.11.0 only; dormant until
# the owner-signed registry selects it.  Nothing here is signed.
CORE_SECURITY_METADATA_PROFILES = (
    _contract(
        "core.security_metadata_read",
        CoreCapabilityClass.SECURITY_METADATA_READ,
        "compiled-core-security-metadata-read-v1",
        (
            "auth_current_user_identity_and_mfa_catalog_contract",
            "config_auth_list_bounded_user_projection_contract",
            "http_config_active_slot_projection_contract",
            "get_config_url_posture_contract",
            "expose_new_entities_get_known_assistants_contract",
            "assist_pipeline_list_projection_contract",
            "conversation_agent_list_projection_contract",
            "get_panels_listing_projection_contract",
        ),
        provider_boundary="direct_ha_api",
        response_contract={
            "commands": [
                "auth/current_user",
                "config/auth/list",
                "http/config",
                "get_config",
                "homeassistant/expose_new_entities/get",
                "assist_pipeline/pipeline/list",
                "conversation/agent/list",
                "get_panels",
            ],
            "payloads": "constant_no_caller_argument_ever_forwarded",
            "expose_new_entities_assistants": [
                "cloud.alexa", "cloud.google_assistant", "conversation",
            ],
            "conversation_agent_list_arguments": "none_no_language_no_country",
            "max_commands": 10,
            "sections": ["users", "mfa", "http_boundary", "urls", "assist", "panels"],
            "always_sent": ["auth/current_user"],
            "users_only": ["config/auth/list"],
            "projection": "positive_per_section_privacy_table_unknown_fields_dropped",
            "identity": "supervisor_topology_plus_core_corroboration_else_other_or_unknown",
            "http_active_slot": "active_config_type_only_never_substituted",
            "missing_field": "not_provided_never_inferred",
            "errors": "core_error_code_to_fixed_reason_code_text_never_echoed",
            "sanitization": "shared_untrusted_data_sanitizer_truncation_last",
            "output": "fixed_byte_cap_whole_item_removal_lowest_priority_first",
            "bounds": {"frame_bytes": 2097152, "auth_bytes": 65536, "max_frames": 12,
                       "max_users": 1000, "max_list_items": 500,
                       "output_bytes": 40000, "max_seconds": 30},
            "never_sent": [
                "auth/long_lived_access_token",
                "auth/sign_path",
                "auth/refresh_tokens",
                "auth/delete_refresh_token",
                "auth/delete_all_refresh_tokens",
                "auth/refresh_token_set_expiry",
                "auth/setup_mfa",
                "auth/depose_mfa",
                "config/auth/create",
                "config/auth/update",
                "config/auth/delete",
                "http/config/configure",
                "http/config/promote",
                "cloud/status",
                "homeassistant/expose_entity",
                "homeassistant/expose_new_entities/set",
                "homeassistant/expose_entity/list",
                "assist_satellite/get_configuration",
                "assist_pipeline/pipeline/create",
                "assist_pipeline/pipeline/update",
                "assist_pipeline/pipeline/delete",
                "assist_pipeline/pipeline/set_preferred",
                "frontend/update_panel",
                "config_entries/options/flow",
                "person/list",
                "supervisor/*",
                "hassio/*",
            ],
            "never_called": ["async_should_expose"],
            "supervisor_requests": "none",
            "write": "none",
        },
    ),
)
# HAMCP-297: one exact configuration-category device entity per call through
# the direct Home Assistant API. Signed-only: owner-signed registry sequence
# 18 signs this profile for Core 2026.11.0 only.
from ..device_configuration import contracts as _device_configuration

CORE_DEVICE_CONFIGURATION_PROFILES = (
    _contract(
        _device_configuration.CAPABILITY_ID,
        CoreCapabilityClass.TYPED_ORDINARY_OPERATION,
        _device_configuration.ADAPTER_ID,
        ("rest_state_entity_shape", "entity_registry_get_contract",
         "device_registry_list_contract", "service_domain_mapping"),
        provider_boundary="direct_ha_api",
        response_contract={
            "provider_contract": _device_configuration.PROVIDER_CONTRACT,
            "core_version": _device_configuration.CORE_VERSION,
            "domains": sorted(_device_configuration.DOMAIN_ACTIONS),
            "actions": list(_device_configuration.ACTIONS),
            "target": "one_exact_registered_config_category_device_entity",
            "target_kinds": [list(item) for item in _device_configuration.ALLOWLIST],
            "null_translation_key": "never_admitted",
            "rest_reads": list(_device_configuration.REST_READS),
            "websocket_reads": list(_device_configuration.READ_COMMANDS),
            "services": {domain: {service: list(keys) for service, keys in services.items()}
                         for domain, services in sorted(_device_configuration.SERVICES.items())},
            "never_sent": list(_device_configuration.NEVER_SENT),
            "numeric": list(_device_configuration.NUMERIC_RULES),
            "unit_converters": list(_device_configuration.UNIT_CONVERTERS),
            "undo": list(_device_configuration.UNDO_RULES),
            "locks": list(_device_configuration.LOCK_IDENTITY),
            "dispatch": "at_most_once_composite_recheck_before_intent_return_response_false",
            "recovery": "read_only_same_core_version_no_redispatch",
            "plan_identity": "none",
            "approval": "none_chat_confirmation_only_when_safety_critical",
        },
        predispatch=("core_identity", "capability_contract", "target_fingerprint",
                     "session_fingerprint", "generation")
        + _device_configuration.PREDISPATCH_CHECKS,
    ),
)
# HAMCP-329/298 (Release 2.6.0): two additive runtime-only contracts for
# Core 2026.11.0, dormant until the one combined 2.6 owner-signed
# ``extend-capabilities`` extension references them exactly.  Like every
# runtime-only contract they are never part of CORE_CAPABILITY_PROFILES, so
# no probe fingerprint moves, and no existing contract changes: scene update
# keeps DELETE never-sent, automation/script delete keeps its v1 contract.
# Scene and helper deletion is reachable only as the separately approved
# undo of a verified Engineering create whose identity was captured at
# creation (design ``HAMCP_329_298`` §3.2-§3.5).
SCENE_CREATE_DELETE_REQUESTS: tuple[str, ...] = (
    "DELETE /api/config/scene/config/{config_id}",
    "GET /api/config/scene/config/{config_id}",
    "GET /api/states/{entity_id}",
    "POST /api/config/scene/config/{config_id}",
    "websocket config/entity_registry/list",
)
CREATED_HELPER_DELETE_REQUESTS: tuple[str, ...] = (
    "GET /api/states/{entity_id}",
    "websocket config/entity_registry/list",
    "websocket input_boolean/delete",
    "websocket input_boolean/list",
    "websocket input_number/delete",
    "websocket input_number/list",
)
CORE_CREATED_OBJECT_PROFILES = (
    _contract(
        "core.scene_create_delete_operation",
        CoreCapabilityClass.SCENE_CREATE_DELETE_OPERATION,
        "compiled-core-scene-create-delete-operation-v1",
        (
            "rest_scene_config_get_by_config_id",
            "rest_scene_config_post_to_absent_config_id",
            "rest_scene_config_delete_no_body",
            "rest_state_get_by_entity_id",
            "websocket_entity_registry_list",
            "scene_config_and_registry_identity_polled_readback",
            "scene_config_registry_state_absence_polled_readback",
            "scene_loaded_state_not_verified_disclosed",
        ),
        provider_boundary="direct_ha_api",
        response_contract={
            "requests": list(SCENE_CREATE_DELETE_REQUESTS),
            "resource_types": ["scene"],
            "registry_platform": "homeassistant",
            "create": {
                "target": (
                    "one_exact_absent_ui_scene_config_id_with_no_scene_"
                    "registry_entry"
                ),
                "route": "POST /api/config/scene/config/{config_id}",
                "arguments": {
                    "config_id": "exact_config_id_becomes_registry_unique_id",
                    "fields": ["entities", "icon", "name"],
                    "name": "required_non_empty_string_max_255_exact_no_trim",
                    "icon": "optional_prefix_colon_name_max_64_null_refused",
                    "entities": (
                        "required_1_to_64_entity_ids_to_bounded_snapshots_"
                        "with_state_null_refused"
                    ),
                    "entity_id": "refused_assigned_by_home_assistant",
                    "body": "full_proposed_configuration_without_id",
                },
                "dispatch": (
                    "at_most_once_scene_config_post_under_one_f3_create_permit_"
                    "bound_to_plan_target_command_and_dispatch_intent"
                ),
                "readback": (
                    "config_exact_and_registry_identity_polled_loaded_state_"
                    "not_verified"
                ),
                "registry_unverified": (
                    "scene_config_stored_registry_unverified_not_success_not_"
                    "rollback_eligible"
                ),
                "concurrency": (
                    "upsert_concurrent_create_of_same_id_overwritten_"
                    "undetected_disclosed"
                ),
            },
            "delete": {
                "target": (
                    "one_exact_engineering_created_scene_with_creation_"
                    "identity"
                ),
                "route": "DELETE /api/config/scene/config/{config_id}",
                "dispatch": (
                    "at_most_once_scene_config_delete_no_body_under_one_f3_"
                    "delete_permit_bound_to_plan_target_command_and_dispatch_"
                    "intent"
                ),
                "absent_target": "400_resource_not_found_no_write",
                "readback": "config_404_registry_absent_state_absent_polled",
            },
            "creation_identity": (
                "captured_under_forward_locks_registry_id_created_at_"
                "modified_at_entity_id_bound_into_plan"
            ),
            "reachability": {
                "create": "create_scene_configuration_plan_action_create",
                "delete": "created_object_rollback_only",
            },
            "never_sent": [
                "scene.apply",
                "scene.create",
                "scene.delete",
                "scene.reload",
                "scene.turn_on",
            ],
            "side_effect": "core_post_write_hook_reloads_all_ui_scenes",
            "loaded_state": "not_verified",
            "recovery": "read_only_no_redispatch",
        },
        predispatch=("core_identity", "capability_contract", "target_fingerprint",
                     "session_fingerprint", "generation"),
    ),
    _contract(
        "core.created_helper_delete_operation",
        CoreCapabilityClass.CREATED_HELPER_DELETE_OPERATION,
        "compiled-core-created-helper-delete-operation-v1",
        (
            "websocket_helper_storage_list",
            "websocket_helper_delete_by_object_id",
            "websocket_entity_registry_list",
            "rest_state_get_by_entity_id",
            "helper_storage_registry_state_absence_polled_readback",
            "helper_absence_runtime_not_disk_durable_disclosed",
        ),
        provider_boundary="direct_ha_api",
        response_contract={
            "requests": list(CREATED_HELPER_DELETE_REQUESTS),
            "target": (
                "one_exact_engineering_created_storage_helper_with_creation_"
                "identity"
            ),
            "resource_types": ["input_boolean", "input_number"],
            "identity_correspondence": {
                "resource_target_domain": "equals_resource_type",
                "object_id": (
                    "equals_storage_id_registry_unique_id_and_delete_argument"
                ),
                "registry_platform": "equals_resource_type",
                "state_read": "by_actual_registry_entity_id",
            },
            "creation_identity": (
                "captured_read_only_under_forward_locks_registry_id_created_at_"
                "modified_at_entity_id_bound_into_plan"
            ),
            "commands": {
                "input_boolean": {"type": "input_boolean/delete",
                                  "argument": "input_boolean_id"},
                "input_number": {"type": "input_number/delete",
                                 "argument": "input_number_id"},
            },
            "dispatch": "at_most_once_ws_helper_delete_by_object_id",
            "absent_target": (
                "ws_not_found_no_write_duplicate_result_frame_ignored"
            ),
            "readback": (
                "storage_list_absent_registry_absent_state_absent_polled_"
                "runtime_not_disk_durable"
            ),
            "reachability": "created_object_rollback_only",
            "never_sent": [
                "input_boolean/create",
                "input_boolean/update",
                "input_number/create",
                "input_number/update",
                "every_other_type_delete",
            ],
            "recovery": "read_only_no_redispatch",
        },
        predispatch=("core_identity", "capability_contract", "target_fingerprint",
                     "session_fingerprint", "generation"),
    ),
)
# HAMCP-346 (Release 2.12.0): one additive runtime-only contract, dormant
# until an owner-signed registry sequence references it exactly.  It is never
# ``core.governed_configuration_operation``, whose signed evidence covered
# only automation, script, input_boolean and input_number.  Like every
# runtime-only contract it is never part of CORE_CAPABILITY_PROFILES, so no
# probe fingerprint moves (design ``HAMCP_346_HELPER_EDITS`` section 5.3).
STORAGE_HELPER_CONFIGURATION_TYPES: tuple[str, ...] = (
    "counter",
    "input_button",
    "input_datetime",
    "input_select",
    "input_text",
    "timer",
)
STORAGE_HELPER_CONFIGURATION_REQUESTS: tuple[str, ...] = tuple(
    sorted(
        f"websocket {helper_type}/{command}"
        for helper_type in STORAGE_HELPER_CONFIGURATION_TYPES
        for command in ("list", "update")
    )
)
CORE_STORAGE_HELPER_CONFIGURATION_PROFILES = (
    _contract(
        "core.storage_collection_helper_configuration_operation",
        CoreCapabilityClass.STORAGE_COLLECTION_HELPER_CONFIGURATION_OPERATION,
        "compiled-core-storage-collection-helper-configuration-operation-v1",
        (
            "websocket_helper_storage_list",
            "websocket_helper_update_by_object_id",
            "helper_storage_item_exact_whole_item_readback",
        ),
        provider_boundary="direct_ha_api",
        response_contract={
            "requests": list(STORAGE_HELPER_CONFIGURATION_REQUESTS),
            "target": "one_exact_existing_storage_collection_helper_item",
            "resource_types": list(STORAGE_HELPER_CONFIGURATION_TYPES),
            "identity_correspondence": {
                "resource_target_domain": "equals_resource_type",
                "object_id": "equals_storage_id_and_update_argument",
                "renamed_entity_id": "fails_closed_as_not_found",
                "duplicate_or_mismatched_item": "fails_closed",
            },
            "commands": {
                helper_type: {
                    "type": f"{helper_type}/update",
                    "argument": f"{helper_type}_id",
                }
                for helper_type in STORAGE_HELPER_CONFIGURATION_TYPES
            },
            "payload": (
                "whole_stored_item_without_id_closed_per_type_fields_every_"
                "core_default_stated"
            ),
            "dispatch": "at_most_once_ws_helper_update_by_object_id",
            "concurrency": "storage_item_fingerprint_rechecked_under_locks",
            "readback": "exact_storage_list_item_id_dropped_no_coercion",
            "reachability": {
                "update": "create_configuration_plan_helper_update",
                "undo": "rollback_change_reverse_update",
            },
            "never_sent": [
                "every_listed_type_create",
                "every_listed_type_delete",
                "every_listed_type_reload",
                "every_service_call",
                "input_boolean/update",
                "input_number/update",
            ],
            "recovery": "read_only_no_redispatch",
        },
        predispatch=("core_identity", "capability_contract", "target_fingerprint",
                     "session_fingerprint", "generation"),
    ),
)
# HAMCP-710 (B10, Josh J4): render_template's admin-only ``condition`` test.
# Its own profile, so drift in Core's condition and trace helpers cannot take
# plain template rendering (core.template_semantics) down with it; a plain
# template never requires it.  Admitted by verified capability checks
# (ADR-025), never by an exact Core version pin.  The one command is
# ``test_condition`` with exactly ``condition`` and an optional dict
# ``variables``; Core answers ``{"result": bool, "template_errors"?: [str]}``.
# Core requires an administrator (``require_admin``): a refused token is the
# classified reason ``condition_test_admin_required``, never a retry.
CORE_TEMPLATE_CONDITION_PROFILES = (
    _contract(
        "core.template_condition",
        CoreCapabilityClass.TEMPLATE_SEMANTICS,
        "compiled-core-template-condition-v1",
        (
            "websocket_test_condition_command",
            "test_condition_boolean_result_contract",
            "test_condition_template_errors_string_list_contract",
        ),
        provider_boundary="direct_ha_api",
        response_contract={
            "command": "test_condition",
            "arguments": {
                "fields": ["condition", "variables"],
                "condition": "json_object_or_list_validated_by_core",
                "variables": "optional_json_object",
                "unrequested_fields": "never_sent",
            },
            "result": {"result": "boolean", "template_errors": "optional_list_of_strings"},
            "admin_only": True,
            "refusals": {
                "unauthorized": "condition_test_admin_required",
                "unknown_command": "condition_test_unavailable",
                "invalid_format": "condition_invalid",
                "home_assistant_error": "condition_failed",
            },
            "dispatch": "at_most_once_per_call_read_only",
        },
    ),
)
# HAMCP-695 (L-E2 F): the one exact config-entry read of a config-entry
# reload (governance/operational_lifecycle.py ``read_config_entry``) at
# planning, at the F3 preflight and at read-back.  Runtime-only: no probe
# fingerprint moves and no probe is dispatched.  Admitted by the HAMCP-156
# capability checks while registry authority is current, never by a version
# pin; without that authority the reload plan and its F3 lease refuse.
CORE_CONFIG_ENTRY_READ_PROFILES = (
    _contract(
        "core.config_entry_read",
        CoreCapabilityClass.CONFIG_ENTRY_READ,
        "compiled-core-config-entry-read-v1",
        ("websocket_config_entries_get_single",),
        provider_boundary="direct_ha_api",
        response_contract={
            "command": "config_entries/get_single",
            "arguments": {"fields": ["entry_id"], "entry_id": "one_exact_config_entry_id"},
            "projection": ["entry_id", "domain", "source", "state"],
            "refused": ["disabled_entry", "ignored_entry"],
            "dispatch": "at_most_once_per_read_read_only",
        },
    ),
)
CORE_RUNTIME_CAPABILITY_PROFILES = (
    CORE_CAPABILITY_PROFILES + CORE_TYPED_OPERATION_PROFILES + CORE_INTEGRATION_INSPECTION_PROFILES
    + CORE_AUTOMATION_BASELINE_PROFILES + CORE_ENTITY_METADATA_PROFILES
    + CORE_ENTITY_AVAILABILITY_EXPOSURE_PROFILES
    + CORE_LABEL_REGISTRY_PROFILES
    + CORE_CONFIGURATION_DELETE_PROFILES
    + CORE_NOVEMBER_BATCH_PROFILES
    + CORE_MARKETPLACE_PROFILES
    + CORE_SECURITY_METADATA_PROFILES
    + CORE_DEVICE_CONFIGURATION_PROFILES
    + CORE_CREATED_OBJECT_PROFILES
    + CORE_THREAD_MATTER_TOPOLOGY_PROFILES
    + CORE_STORAGE_HELPER_CONFIGURATION_PROFILES
    + CORE_TEMPLATE_CONDITION_PROFILES
    + CORE_CONFIG_ENTRY_READ_PROFILES
)


def compiled_exact_authority(version: str) -> tuple[CoreAuthoritySelection, ...]:
    """Return compiled per-capability decisions for one exact release."""

    release = next(
        (item for item in SUPPORTED_CORE_RELEASES if item[0] == version),
        None,
    )
    if release is None:
        return ()
    source_version, source_commit, image_digest = release
    exact_authority = CORE_2026_9_RELEASE_AUTHORITIES.get(version)
    result: list[CoreAuthoritySelection] = []
    for profile in CORE_CAPABILITY_PROFILES:
        status, reason = (
            CoreAuthorityStatus.POSITIVE,
            "compiled_exact_release",
        )
        result.append(
            CoreAuthoritySelection(
                source=CoreAuthoritySource.COMPILED_EXACT,
                status=status,
                profile_id=profile.profile_id,
                profile_version=profile.profile_version,
                adapter_id=profile.adapter_id,
                subject_identity=CORE_IDENTITY,
                subject_version=source_version,
                protocol=CORE_PROTOCOL,
                capability_ids=(profile.capability_id,),
                reason_code=reason,
                evidence_fingerprint=fingerprint(
                    {
                        "model": "compiled-core-release-authority-v2",
                        "version": source_version,
                        "source_commit": source_commit,
                        "image_digest": image_digest,
                        "source_tree": (
                            exact_authority["source_tree"]
                            if exact_authority is not None
                            else None
                        ),
                        "profile": profile.to_mapping(),
                        "status": status.value,
                        "reason_code": reason,
                    }
                ),
            )
        )
    return tuple(result)


__all__ = [
    "CORE_2026_9_1_AUTHORITY",
    "CORE_2026_9_AUTHORITY",
    "CORE_2026_9_RELEASE_AUTHORITIES",
    "CORE_CAPABILITY_PROFILES",
    "CORE_TYPED_OPERATION_PROFILES",
    "CORE_ENTITY_METADATA_PROFILES",
    "CORE_ENTITY_AVAILABILITY_EXPOSURE_PROFILES",
    "CORE_LABEL_REGISTRY_PROFILES",
    "CORE_CONFIGURATION_DELETE_PROFILES",
    "CORE_NOVEMBER_BATCH_PROFILES",
    "CORE_MARKETPLACE_PROFILES",
    "CORE_SECURITY_METADATA_PROFILES",
    "CORE_DEVICE_CONFIGURATION_PROFILES",
    "CORE_CREATED_OBJECT_PROFILES",
    "CORE_THREAD_MATTER_TOPOLOGY_PROFILES",
    "CORE_STORAGE_HELPER_CONFIGURATION_PROFILES",
    "CORE_TEMPLATE_CONDITION_PROFILES",
    "CORE_CONFIG_ENTRY_READ_PROFILES",
    "CORE_RUNTIME_CAPABILITY_PROFILES",
    "SUPPORTED_CORE_RELEASES",
    "compiled_exact_authority",
]
