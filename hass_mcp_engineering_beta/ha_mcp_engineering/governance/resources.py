"""Fixed Home Assistant configuration-resource adapters for governed changes.

This module deliberately exposes resource operations rather than transport
paths or WebSocket command names.  Callers cannot use it as a general Home
Assistant write transport.
"""

from __future__ import annotations

from dataclasses import dataclass
import datetime
import math
import re
from typing import Any
from warnings import catch_warnings, simplefilter

from ..clients.paths import UnsafeRequestPathError, rest_path
from ..clients.rest import (
    ExpectedHttpStatus,
    HomeAssistantRestClient,
    carried_provider_reason,
)
from ..clients.websocket import HomeAssistantWebSocketClient
from ..errors import AuthorizationError, HomeAssistantApiError
from ..request_context import mark_provider_send
from ..sanitization import (
    MARKER_COLLISION_CATEGORY,
    SegmentMemo,
    record_marker_collision_refusal,
    rescan_stored_plan,
    sanitize_stored_record,
    sanitize_untrusted_data,
)
from .normalize import (
    AUTOMATION_VERIFICATION_NORMALIZATION_VERSION,
    AutomationVerificationNormalizationError,
    normalize_automation,
    normalize_automation_for_verification,
    stable_hash,
    structured_diff,
)
from .validation import (
    READ_ONLY_REGISTRY_METADATA_WARNING,
    validate_automation,
)
from .entity_metadata import (
    ENTITY_METADATA_BINDINGS_KEY,
    ENTITY_METADATA_RESOURCE_TYPE,
    MANAGED_FIELDS as ENTITY_METADATA_MANAGED_FIELDS,
    EntityRegistryMetadataGateway,
    bound_reference_ids,
    normalize_entry as normalize_entity_metadata_entry,
    proposed_errors as entity_metadata_proposed_errors,
    update_command as entity_metadata_update_command,
    validate_entity_id,
)
from . import entity_availability_exposure as availability_exposure
from .entity_availability_exposure import (
    RESOURCE_TYPES as AVAILABILITY_EXPOSURE_RESOURCE_TYPES,
    EntityAvailabilityExposureGateway,
)
from . import label_registry
from .label_registry import LABEL_RESOURCE_TYPE, LabelRegistryGateway
from . import helper_options
from .helper_options import RESOURCE_TYPE as HELPER_OPTIONS_RESOURCE_TYPE
from . import dashboard_metadata
from .dashboard_metadata import (
    RESOURCE_TYPE as DASHBOARD_METADATA_RESOURCE_TYPE,
    DashboardMetadataGateway,
)
from . import scene_configuration
from .scene_configuration import (
    RESOURCE_TYPE as SCENE_CONFIGURATION_RESOURCE_TYPE,
    SceneConfigurationGateway,
)


RESOURCE_NORMALIZATION_VERSION = 2
_HELPER_OPTIONS_GENERIC_REFUSAL = (
    "config entry helper options are read and written only through the "
    "governed options gateway"
)
# HAMCP-346: storage-collection helpers whose stored settings are edited by
# one whole-item ``{type}/update``.  This gateway never creates them.
UPDATE_ONLY_HELPER_TYPES = frozenset(
    {
        "counter",
        "input_button",
        "input_datetime",
        "input_select",
        "input_text",
        "timer",
    }
)
SUPPORTED_RESOURCE_TYPES = frozenset(
    {
        "automation",
        "script",
        "input_boolean",
        "input_number",
        *UPDATE_ONLY_HELPER_TYPES,
        ENTITY_METADATA_RESOURCE_TYPE,
        *AVAILABILITY_EXPOSURE_RESOURCE_TYPES,
        LABEL_RESOURCE_TYPE,
        HELPER_OPTIONS_RESOURCE_TYPE,
        DASHBOARD_METADATA_RESOURCE_TYPE,
        SCENE_CONFIGURATION_RESOURCE_TYPE,
    }
)
SUPPORTED_HELPER_TYPES = (
    frozenset({"input_boolean", "input_number"}) | UPDATE_ONLY_HELPER_TYPES
)

_SCRIPT_ID_CHARACTERS = frozenset(
    "abcdefghijklmnopqrstuvwxyz0123456789_"
)
_HELPER_OBJECT_ID_CHARACTERS = _SCRIPT_ID_CHARACTERS
_SCRIPT_FIELDS = frozenset(
    {
        "alias",
        "category",
        "description",
        "fields",
        "icon",
        "id",
        "max",
        "max_exceeded",
        "mode",
        "sequence",
        "trace",
        "variables",
    }
)
_INPUT_BOOLEAN_FIELDS = frozenset({"icon", "initial", "name"})
_INPUT_NUMBER_FIELDS = frozenset(
    {
        "device_class",
        "icon",
        "initial",
        "max",
        "min",
        "mode",
        "name",
        "step",
        "unit_of_measurement",
    }
)
_SCRIPT_MODES = frozenset({"single", "restart", "queued", "parallel"})
_RESERVED_SCRIPT_IDS = frozenset({"reload", "toggle", "turn_off", "turn_on"})
_LOG_LEVELS = frozenset(
    {"debug", "info", "warning", "error", "critical", "silent"}
)
_INPUT_NUMBER_MODES = frozenset({"box", "slider"})
# REST-backed configuration types; each has one literal route template.
_CONFIG_ENDPOINTS = frozenset({"automation", "script"})
_HELPER_ID_FIELDS = {
    helper_type: f"{helper_type}_id"
    for helper_type in sorted(SUPPORTED_HELPER_TYPES)
}
_SAFE_HELPER_CREATE_NAME = re.compile(
    r"[A-Za-z0-9]+(?:[ _-]+[A-Za-z0-9]+)*"
)

# HAMCP-346.  Core's ``{type}/update`` replaces the whole stored item, coerces
# loose input and fills defaults.  ``validate_resource`` accepts, for these
# types, exactly the proposals Core 2026.11.3 stores unchanged (class C of
# docs/evidence/hamcp346/storage-update-truth-table.json), so an approved
# plan and the stored result are the same item.
_STORAGE_HELPER_FIELDS: dict[str, frozenset[str]] = {
    "counter": frozenset(
        {
            "icon",
            "initial",
            "maximum",
            "minimum",
            "name",
            "restore",
            "step",
        }
    ),
    "input_button": frozenset({"icon", "name"}),
    "input_datetime": frozenset(
        {"has_date", "has_time", "icon", "initial", "name"}
    ),
    "input_select": frozenset({"icon", "initial", "name", "options"}),
    "input_text": frozenset(
        {
            "icon",
            "initial",
            "max",
            "min",
            "mode",
            "name",
            "pattern",
            "unit_of_measurement",
        }
    ),
    "timer": frozenset({"duration", "icon", "name", "restore"}),
}
# Fields Core fills with a default when a proposal omits them.  A proposal
# must state each one, or Core would store an item the plan did not show.
_STORAGE_HELPER_CORE_DEFAULTS: dict[str, dict[str, Any]] = {
    "counter": {
        "initial": 0,
        "maximum": None,
        "minimum": None,
        "restore": True,
        "step": 1,
    },
    "input_button": {},
    "input_datetime": {"has_date": False, "has_time": False},
    "input_select": {},
    "input_text": {"max": 100, "min": 0, "mode": "text"},
    "timer": {"duration": "0:00:00", "restore": False},
}
_INPUT_TEXT_MODES = frozenset({"password", "text"})
_INPUT_TEXT_MAX_LENGTH = 255
# A new ``pattern`` is compiled to check it.  Compiling costs up to about a
# millisecond per character, so only a pattern this short is compiled.
_INPUT_TEXT_PATTERN_MAX_LENGTH = 255
_STORAGE_HELPER_TEXT_MAX_LENGTH = 255
# Core keeps a state of at most 255 characters; a longer selected option
# makes the state fall back to unknown (core.py StateMachine
# async_set_internal).
_INPUT_SELECT_OPTION_MAX_LENGTH = 255
# The one duration form Core stores.  ASCII digits only, and never ``$`` or
# ``\d``: both would let a trailing newline or another script's digits pass.
_TIMER_DURATION = re.compile(r"(0|[1-9][0-9]*):[0-5][0-9]:[0-5][0-9]")
# Core keeps a duration as a ``timedelta``, whose largest value is this many
# whole hours (plus 59:59).
_TIMER_CORE_MAX_HOURS = 23999999999
# Starting a timer adds its duration to the current time, which overflows
# after the year 9999: from about 69890000 hours at the end of 2026.  The
# refusal uses this fixed bound, so it does not depend on the date.
_TIMER_START_MAX_HOURS = 50000000
_TIMER_LONG_WARNING_HOURS = 99999
_HOURS_PER_YEAR = 8766
# A browser reads JSON numbers as doubles, exact up to this magnitude.
_COUNTER_BROWSER_EXACT = 2**53 - 1
# Core's store writer (orjson) refuses an integer outside this range.
_COUNTER_STORE_MINIMUM = -(2**63)
_COUNTER_STORE_MAXIMUM = 2**64 - 1
# How Core 2026.11.3 (92da9f15) reads input_datetime ``initial`` at start-up
# (input_datetime/entity.py parse_initial_datetime): util/dt.py
# parse_datetime with both parts, parse_date with the date only, parse_time
# with the time only.  parse_date and parse_time are reproduced exactly, and
# parse_datetime's regular-expression path uses Core's own DATETIME_RE.
# Core tries ciso8601 first; Engineering does not ship it, so a spelling
# only ciso8601 reads (such as a compact, week-date, date-only or hour-only
# form) is refused as one Engineering cannot confirm.
_DATETIME_RE = re.compile(
    r"(?P<year>\d{4})-(?P<month>\d{1,2})-(?P<day>\d{1,2})"
    r"[T ](?P<hour>\d{1,2}):(?P<minute>\d{1,2})"
    r"(?::(?P<second>\d{1,2})(?:\.(?P<microsecond>\d{1,6})\d{0,6})?)?"
    r"(?P<tzinfo>Z|[+-]\d{2}(?::?\d{2}(?::?\d{2})?)?)?$"
)
_DATE_STR_FORMAT = "%Y-%m-%d"
# J-5: fields a plan may keep at their current stored value without stating
# it, because the read view shows only presence and length.
KEEP_CURRENT_FIELDS: dict[str, frozenset[str]] = {
    "input_text": frozenset({"initial"}),
}
# J-5: fields a plan, its diff and its approval page describe by presence and
# length only, changed or not.
PRESENCE_AND_LENGTH_FIELDS: dict[str, frozenset[str]] = {
    "input_text": frozenset({"initial"}),
}
_OPTION_SUMMARY_LIMIT = 50
# J-6: Core's number device classes and the units Core accepts for each.
# ``None`` inside a set means "no unit"; a ``None`` value means Core has no
# unit rule for that class.  Equal to ``number_device_class_units`` in the
# HAMCP-346 truth table, which a test compares.
_NUMBER_DEVICE_CLASS_UNITS: dict[str, frozenset[str | None] | None] = {
    "absolute_humidity": frozenset({"g/m\u00b3", "mg/m\u00b3"}),
    "apparent_power": frozenset({"VA", "kVA", "mVA"}),
    "aqi": frozenset({None}),
    "area": frozenset(
        {
            "ac", "cm\u00b2", "ft\u00b2", "ha", "in\u00b2", "km\u00b2",
            "mi\u00b2", "mm\u00b2", "m\u00b2", "yd\u00b2",
        }
    ),
    "atmospheric_pressure": frozenset(
        {
            "Pa", "atm", "bar", "cbar", "hPa", "inHg", "inH\u2082O", "kPa",
            "mPa", "mbar", "mmHg", "psi",
        }
    ),
    "battery": frozenset({"%"}),
    "blood_glucose_concentration": frozenset({"mg/dL", "mmol/L"}),
    "carbon_dioxide": frozenset({"ppm"}),
    "carbon_monoxide": frozenset(
        {
            "mg/m\u00b3", "ppb", "ppm", "\u03bcg/m\u00b3",
        }
    ),
    "conductivity": frozenset({"S/cm", "mS/cm", "\u03bcS/cm"}),
    "current": frozenset({"A", "mA", "\u03bcA"}),
    "data_rate": frozenset(
        {
            "B/s", "GB/s", "Gbit/s", "GiB/s", "KiB/s", "MB/s", "Mbit/s",
            "MiB/s", "bit/s", "kB/s", "kbit/s",
        }
    ),
    "data_size": frozenset(
        {
            "B", "EB", "EiB", "GB", "Gbit", "GiB", "KiB", "MB", "Mbit", "MiB",
            "PB", "PiB", "TB", "TiB", "YB", "YiB", "ZB", "ZiB", "bit", "kB",
            "kbit",
        }
    ),
    "distance": frozenset(
        {
            "cm", "ft", "in", "km", "m", "mi", "mm", "nmi", "yd",
        }
    ),
    "duration": frozenset({"d", "h", "min", "ms", "s", "\u03bcs"}),
    "energy": frozenset(
        {
            "GJ", "GWh", "Gcal", "J", "MJ", "MWh", "Mcal", "TWh", "Wh", "cal",
            "kJ", "kWh", "kcal", "mWh", "thm",
        }
    ),
    "energy_distance": frozenset({"Wh/km", "kWh/100km", "km/kWh", "mi/kWh"}),
    "energy_storage": frozenset(
        {
            "GJ", "GWh", "Gcal", "J", "MJ", "MWh", "Mcal", "TWh", "Wh", "cal",
            "kJ", "kWh", "kcal", "mWh", "thm",
        }
    ),
    "frequency": frozenset({"GHz", "Hz", "MHz", "kHz", "mHz"}),
    "gas": frozenset({"CCF", "L", "MCF", "ft\u00b3", "m\u00b3"}),
    "humidity": frozenset({"%"}),
    "illuminance": frozenset({"lx"}),
    "irradiance": frozenset({"BTU/(h\u22c5ft\u00b2)", "W/m\u00b2"}),
    "moisture": frozenset({"%"}),
    "monetary": None,
    "nitrogen_dioxide": frozenset({"ppb", "ppm", "\u03bcg/m\u00b3"}),
    "nitrogen_monoxide": frozenset({"ppb", "\u03bcg/m\u00b3"}),
    "nitrous_oxide": frozenset({"\u03bcg/m\u00b3"}),
    "ozone": frozenset({"ppb", "ppm", "\u03bcg/m\u00b3"}),
    "ph": frozenset({None}),
    "pm1": frozenset({"\u03bcg/m\u00b3"}),
    "pm10": frozenset({"\u03bcg/m\u00b3"}),
    "pm25": frozenset({"\u03bcg/m\u00b3"}),
    "pm4": frozenset({"\u03bcg/m\u00b3"}),
    "power": frozenset({"GW", "MW", "TW", "W", "kW", "mW"}),
    "power_factor": frozenset({"%", None}),
    "precipitation": frozenset({"cm", "in", "mm"}),
    "precipitation_intensity": frozenset({"in/d", "in/h", "mm/d", "mm/h"}),
    "pressure": frozenset(
        {
            "Pa", "atm", "bar", "cbar", "hPa", "inHg", "inH\u2082O", "kPa",
            "mPa", "mbar", "mmHg", "psi",
        }
    ),
    "radon": frozenset({"Bq/m\u00b3", "pCi/L"}),
    "reactive_energy": frozenset({"kvarh", "varh"}),
    "reactive_power": frozenset({"kvar", "mvar", "var"}),
    "signal_strength": frozenset({"dB", "dBm"}),
    "sound_pressure": frozenset({"dB", "dBA"}),
    "speed": frozenset(
        {
            "Beaufort", "ft/s", "in/d", "in/h", "in/s", "km/h", "kn", "m/min",
            "m/s", "mm/d", "mm/h", "mm/s", "mph",
        }
    ),
    "sulphur_dioxide": frozenset({"ppb", "\u03bcg/m\u00b3"}),
    "temperature": frozenset({"K", "\u00b0C", "\u00b0F"}),
    "temperature_delta": frozenset({"K", "\u00b0C", "\u00b0F"}),
    "volatile_organic_compounds": frozenset({"mg/m\u00b3", "\u03bcg/m\u00b3"}),
    "volatile_organic_compounds_parts": frozenset({"ppb", "ppm"}),
    "voltage": frozenset({"MV", "V", "kV", "mV", "\u03bcV"}),
    "volume": frozenset(
        {
            "CCF", "L", "MCF", "fl. oz.", "ft\u00b3", "gal", "mL", "m\u00b3",
        }
    ),
    "volume_flow_rate": frozenset(
        {
            "L/h", "L/min", "L/s", "ft\u00b3/min", "gal/d", "gal/h", "gal/min",
            "mL/s", "m\u00b3/h", "m\u00b3/min", "m\u00b3/s",
        }
    ),
    "volume_storage": frozenset(
        {
            "CCF", "L", "MCF", "fl. oz.", "ft\u00b3", "gal", "mL", "m\u00b3",
        }
    ),
    "water": frozenset({"CCF", "L", "MCF", "ft\u00b3", "gal", "m\u00b3"}),
    "weight": frozenset({"g", "kg", "lb", "mg", "oz", "st", "\u03bcg"}),
    "wind_direction": frozenset({"\u00b0"}),
    "wind_speed": frozenset(
        {
            "Beaufort", "ft/s", "in/s", "km/h", "kn", "m/min", "m/s", "mm/s",
            "mph",
        }
    ),
}


def _config_route(resource_type: str, resource_id: str):
    """Bind the resource ID into its fixed literal configuration route."""

    if resource_type == "automation":
        return rest_path("/config/automation/config/{}", resource_id)
    if resource_type == "script":
        return rest_path("/config/script/config/{}", resource_id)
    raise UnsafeRequestPathError("unregistered_route")


class ConfigurationMutationNotDispatchedError(HomeAssistantApiError):
    """A bounded resource adapter proved that no mutation was dispatched."""

    mutation_dispatched = False
    mutation_completed = False

    def __init__(
        self,
        message: str | None = None,
        *,
        details: dict[str, Any] | None = None,
        call_not_sent: bool = False,
    ) -> None:
        super().__init__(message, details=details)
        # HAMCP-181 b2-L: set only by a raise site that runs strictly before
        # the write is sent.  A received rejection never sets it.
        self.call_not_sent = call_not_sent is True


class ConfigurationMutationCompletedUnexpectedlyError(
    HomeAssistantApiError
):
    """A bounded resource adapter proved an unintended mutation completed."""

    mutation_dispatched = True
    mutation_completed = True


@dataclass(frozen=True)
class ResourceVerificationComparison:
    """Bounded post-write comparison evidence without configuration bodies."""

    raw_approved_fingerprint: str | None
    raw_observed_fingerprint: str | None
    binding_approved_fingerprint: str | None
    binding_observed_fingerprint: str | None
    normalized_approved_fingerprint: str | None
    normalized_observed_fingerprint: str | None
    canonicalization_categories: tuple[str, ...]
    mismatch_categories: tuple[str, ...]
    semantic_match: bool
    normalization_valid: bool
    observed_available: bool
    verification_normalization_version: int | None


def validate_resource(
    resource_type: str,
    resource_id: str,
    proposed_config: Any,
    sensitive_values: tuple[str, ...] = (),
) -> tuple[bool, list[str], list[str]]:
    """Validate one supported resource without performing I/O."""

    if resource_type not in SUPPORTED_RESOURCE_TYPES:
        return (
            False,
            ["resource_type is not supported for governed configuration writes"],
            [],
        )

    if resource_type == "automation":
        valid, errors, warnings = validate_automation(
            resource_id, proposed_config
        )
    elif resource_type == ENTITY_METADATA_RESOURCE_TYPE:
        # The complete registry entry plus its plan bindings; the reviewed
        # entry contract is owned by ``entity_metadata``.
        errors = entity_metadata_proposed_errors(resource_id, proposed_config)
        warnings = []
    elif resource_type in AVAILABILITY_EXPOSURE_RESOURCE_TYPES:
        # The complete registry entry plus its closed 069B plan bindings.
        errors = availability_exposure.proposed_errors(
            resource_type, resource_id, proposed_config
        )
        warnings = []
    elif resource_type == LABEL_RESOURCE_TYPE:
        # HAMCP-165: the reviewed label fields plus the closed plan bindings.
        errors = label_registry.proposed_errors(resource_id, proposed_config)
        warnings = []
    elif resource_type == HELPER_OPTIONS_RESOURCE_TYPE:
        # HAMCP-232: only the closed options intent built by the planner.
        errors = helper_options.intent_errors(resource_id, proposed_config)
        warnings = []
    elif resource_type == DASHBOARD_METADATA_RESOURCE_TYPE:
        # HAMCP-106: the complete final metadata state, content bound.
        errors = dashboard_metadata.proposed_errors(resource_id, proposed_config)
        warnings = []
    elif resource_type == SCENE_CONFIGURATION_RESOURCE_TYPE:
        # HAMCP-071: the complete final scene state, stored config bound.
        errors = scene_configuration.proposed_errors(resource_id, proposed_config)
        warnings = []
    else:
        errors = _validate_resource_id(resource_type, resource_id)
        warnings: list[str] = []
        if not isinstance(proposed_config, dict):
            errors.append("proposed_config must be an object")
            return False, errors, warnings
        if not _mapping_keys_are_strings(proposed_config):
            errors.append("configuration keys must be strings")
        if resource_type == "script":
            errors.extend(_validate_script(proposed_config))
            if "id" in proposed_config and proposed_config["id"] != resource_id:
                errors.append("script config id must match target resource_id")
            metadata_error = _registry_category_error(
                proposed_config.get("category")
            ) if "category" in proposed_config else None
            if metadata_error:
                errors.append(f"script {metadata_error}")
            elif "category" in proposed_config:
                warnings.append(READ_ONLY_REGISTRY_METADATA_WARNING)
        elif resource_type == "input_boolean":
            errors.extend(_validate_input_boolean(proposed_config))
        elif resource_type == "input_number":
            errors.extend(_validate_input_number(proposed_config))
        elif resource_type in UPDATE_ONLY_HELPER_TYPES:
            errors.extend(
                _validate_update_only_helper(resource_type, proposed_config)
            )
        else:
            # A type added to the supported set without its own validator
            # must not borrow another type's.
            errors.append(
                "resource_type is not supported for governed configuration "
                "writes"
            )

    if isinstance(proposed_config, dict):
        errors.extend(
            # Also run at approve, apply and recovery of a stored plan, so it
            # judges as the release that stored it. A new plan passes the
            # strict gate on its complete record as well.
            persistence_safety_errors(
                proposed_config, sensitive_values, stored_record=True
            )
        )
    return not errors, _deduplicate(errors), warnings


def validate_resource_create_identity(
    resource_type: str,
    resource_id: str,
    proposed_config: Any,
) -> list[str]:
    """Fail closed when Home Assistant cannot generate the approved helper ID.

    Home Assistant's storage-helper create commands derive an object ID from
    ``name`` and do not accept an explicit ID.  Dev14 therefore permits only a
    conservative ASCII subset whose generated object ID is deterministic and
    must exactly equal the approved target.
    """

    if resource_type not in SUPPORTED_HELPER_TYPES:
        return []
    if resource_type in UPDATE_ONLY_HELPER_TYPES:
        return [_update_only_helper_refusal(resource_type)]
    try:
        _, object_id = _split_helper_entity_id(resource_type, resource_id)
    except ValueError as exc:
        return [str(exc)]
    if not isinstance(proposed_config, dict):
        return ["helper create configuration must be an object"]
    name = proposed_config.get("name")
    if not isinstance(name, str) or not _SAFE_HELPER_CREATE_NAME.fullmatch(
        name
    ):
        return [
            "helper create name must use only ASCII letters, numbers, "
            "spaces, hyphens, or underscores and cannot start or end with "
            "a separator"
        ]
    generated_object_id = re.sub(r"[ _-]+", "_", name).lower()
    if generated_object_id != object_id:
        return [
            "helper create target_id must exactly match the deterministic "
            "object ID derived from name"
        ]
    return []


def normalize_resource_config(
    resource_type: str, config: dict[str, Any] | None
) -> dict[str, Any] | None:
    """Return the deterministic configuration representation used for binding."""

    _require_supported_type(resource_type)
    if config is None:
        return None
    if not isinstance(config, dict):
        raise TypeError("resource configuration must be an object or null")
    if resource_type == "automation":
        return normalize_automation(config)
    if resource_type == ENTITY_METADATA_RESOURCE_TYPE:
        return normalize_entity_metadata_entry(config)
    if resource_type in AVAILABILITY_EXPOSURE_RESOURCE_TYPES:
        return availability_exposure.normalize_entry(config)
    if resource_type == LABEL_RESOURCE_TYPE:
        return label_registry.normalize_entry(config)
    if resource_type == HELPER_OPTIONS_RESOURCE_TYPE:
        # A visible options baseline or the closed intent, both compared
        # exactly as Core stores JSON.
        return helper_options.canonical_copy(config)
    if resource_type == DASHBOARD_METADATA_RESOURCE_TYPE:
        return dashboard_metadata.normalize_state(config)
    if resource_type == SCENE_CONFIGURATION_RESOURCE_TYPE:
        return scene_configuration.normalize_state(config)
    normalized = {
        key: value
        for key, value in config.items()
        if key != "id"
        and not (
            resource_type == "script" and key == "category"
        )
    }
    if resource_type == "input_number":
        for key in ("min", "max", "step", "initial"):
            if key in normalized and _is_number(normalized[key]):
                normalized[key] = float(normalized[key])
    return _canonical(normalized)


def configuration_write_config(
    resource_type: str, config: dict[str, Any]
) -> dict[str, Any]:
    """Return only fields accepted by the selected mutation transport.

    Home Assistant read providers may enrich automation and script records
    with entity-registry metadata. That metadata is planning context, not part
    of the REST configuration contract and is never written by this gateway.
    """

    _require_supported_type(resource_type)
    if not isinstance(config, dict):
        raise TypeError("resource configuration must be an object")
    if resource_type not in _CONFIG_ENDPOINTS:
        return dict(config)
    return {
        key: value
        for key, value in config.items()
        if key not in {"id", "category"}
    }


def resource_fingerprint(
    resource_type: str, config: dict[str, Any] | None
) -> str:
    """Hash an exact normalized resource state, including absence."""

    return stable_hash(normalize_resource_config(resource_type, config))


def compare_resource_verification(
    resource_type: str,
    approved: dict[str, Any] | None,
    observed: dict[str, Any] | None,
    *,
    observed_available: bool = True,
) -> ResourceVerificationComparison:
    """Compare a post-write readback under reviewed resource semantics.

    Binding fingerprints remain the existing plan/stale-state contract. The
    additional normalized fingerprints are verification-only and never feed
    immutable plan or policy hashes.
    """

    _require_supported_type(resource_type)
    raw_approved_fingerprint = _safe_raw_fingerprint(approved)
    raw_observed_fingerprint = (
        _safe_raw_fingerprint(observed) if observed_available else None
    )
    binding_approved_fingerprint = _safe_binding_fingerprint(
        resource_type, approved
    )
    binding_observed_fingerprint = (
        _safe_binding_fingerprint(resource_type, observed)
        if observed_available
        else None
    )
    try:
        if resource_type == "automation":
            normalized_approved, approved_categories = (
                normalize_automation_for_verification(approved)
            )
            if observed_available:
                normalized_observed, observed_categories = (
                    normalize_automation_for_verification(observed)
                )
            else:
                normalized_observed = None
                observed_categories = ()
        else:
            normalized_approved = normalize_resource_config(
                resource_type, approved
            )
            normalized_observed = (
                normalize_resource_config(resource_type, observed)
                if observed_available
                else None
            )
            approved_categories = ()
            observed_categories = ()
            if (
                resource_type in AVAILABILITY_EXPOSURE_RESOURCE_TYPES
                and normalized_observed is not None
                and normalized_approved is not None
            ):
                # Only a non-target Alexa key that went from absent to present
                # is tolerated, and it is always reported.
                bindings = (
                    approved.get(availability_exposure.BINDINGS_KEY)
                    if isinstance(approved, dict)
                    else None
                )
                normalized_observed, tolerated = availability_exposure.mask_tolerated(
                    normalized_approved,
                    normalized_observed,
                    bindings.get("assistant") if isinstance(bindings, dict) else None,
                )
                observed_categories = tuple(
                    f"tolerated_new_exposure_key:{assistant}"
                    for assistant in tolerated
                )
    except (
        AutomationVerificationNormalizationError,
        TypeError,
        ValueError,
    ) as exc:
        mismatch_category = (
            exc.category
            if isinstance(exc, AutomationVerificationNormalizationError)
            else (
                "automation_verification_structure"
                if resource_type == "automation"
                else "configuration_verification_structure"
            )
        )
        return ResourceVerificationComparison(
            raw_approved_fingerprint=raw_approved_fingerprint,
            raw_observed_fingerprint=raw_observed_fingerprint,
            binding_approved_fingerprint=binding_approved_fingerprint,
            binding_observed_fingerprint=binding_observed_fingerprint,
            normalized_approved_fingerprint=None,
            normalized_observed_fingerprint=None,
            canonicalization_categories=(),
            mismatch_categories=(mismatch_category,),
            semantic_match=False,
            normalization_valid=False,
            observed_available=observed_available,
            verification_normalization_version=(
                AUTOMATION_VERIFICATION_NORMALIZATION_VERSION
                if resource_type == "automation"
                else None
            ),
        )

    normalized_approved_fingerprint = stable_hash(normalized_approved)
    normalized_observed_fingerprint = (
        stable_hash(normalized_observed) if observed_available else None
    )
    semantic_match = (
        observed_available
        and normalized_approved_fingerprint
        == normalized_observed_fingerprint
    )
    mismatch_categories: tuple[str, ...] = ()
    if not observed_available:
        mismatch_categories = ("readback_unavailable",)
    elif not semantic_match:
        difference = structured_resource_diff(
            resource_type,
            normalized_approved,
            normalized_observed or {},
        )
        allowed = {
            "alias",
            "description",
            "mode",
            "maximum_runs",
            "triggers",
            "conditions",
            "actions",
            "variables",
            "trace_settings",
            "blueprint_usage",
            "icon",
            "initial",
            "max",
            "min",
            "name",
            "sequence",
            "step",
            "unit_of_measurement",
            "device_class",
            "duration",
            "has_date",
            "has_time",
            "maximum",
            "minimum",
            "options",
            "pattern",
            "restore",
            *ENTITY_METADATA_MANAGED_FIELDS,
            "registry_guard",
            "registry_id",
            "disabled_by",
            "exposure",
            "options_guard",
            "color",
            "label_id",
        }
        mismatch_categories = tuple(
            sorted(
                {
                    field if field in allowed else "other_configuration"
                    for item in difference.get("changed_fields", [])
                    if isinstance(item, dict)
                    and isinstance((field := item.get("field")), str)
                }
            )[:10]
        ) or ("configuration",)
    return ResourceVerificationComparison(
        raw_approved_fingerprint=raw_approved_fingerprint,
        raw_observed_fingerprint=raw_observed_fingerprint,
        binding_approved_fingerprint=binding_approved_fingerprint,
        binding_observed_fingerprint=binding_observed_fingerprint,
        normalized_approved_fingerprint=(
            normalized_approved_fingerprint
        ),
        normalized_observed_fingerprint=(
            normalized_observed_fingerprint
        ),
        canonicalization_categories=tuple(
            sorted(set(approved_categories) | set(observed_categories))
        ),
        mismatch_categories=mismatch_categories,
        semantic_match=semantic_match,
        normalization_valid=True,
        observed_available=observed_available,
        verification_normalization_version=(
            AUTOMATION_VERIFICATION_NORMALIZATION_VERSION
            if resource_type == "automation"
            else None
        ),
    )


def _safe_raw_fingerprint(value: Any) -> str | None:
    if not _mapping_keys_are_strings(value):
        return None
    try:
        return stable_hash(_canonical(value))
    except (TypeError, ValueError):
        return None


def _safe_binding_fingerprint(
    resource_type: str, value: dict[str, Any] | None
) -> str | None:
    try:
        return resource_fingerprint(resource_type, value)
    except (TypeError, ValueError):
        return None


def structured_resource_diff(
    resource_type: str,
    current: dict[str, Any] | None,
    proposed: dict[str, Any],
) -> dict[str, Any]:
    """Describe a deterministic top-level resource configuration difference."""

    _require_supported_type(resource_type)
    if resource_type == "automation":
        return structured_diff(current, proposed)

    before = normalize_resource_config(resource_type, current) or {}
    after = normalize_resource_config(resource_type, proposed) or {}
    # HAMCP-346: Core stores these types exactly as given, so ``1``, ``1.0``
    # and ``true`` differ, and an absent field differs from a stored null.
    exact = resource_type in UPDATE_ONLY_HELPER_TYPES
    changed: list[dict[str, Any]] = []
    unchanged: list[str] = []
    for key in sorted(set(before) | set(after)):
        if (
            _field_carried(key, after, before)
            if exact
            else before.get(key) == after.get(key)
        ):
            unchanged.append(key)
            continue
        change_type = (
            "added"
            if key not in before
            else "removed"
            if key not in after
            else "modified"
        )
        changed.append(
            {
                "field": key,
                "change_type": change_type,
                "before": _field_summary(resource_type, key, before),
                "after": _field_summary(resource_type, key, after),
            }
        )
    return {
        "has_changes": bool(changed),
        "changed_fields": changed,
        "unchanged_fields": unchanged,
        "meaningful_change_count": len(changed),
    }


def resource_identity_matches(
    resource_type: str,
    resource_id: str,
    config: dict[str, Any] | None,
) -> bool:
    """Verify response identity separately from behavioral normalization."""

    if resource_type not in SUPPORTED_RESOURCE_TYPES or not isinstance(
        config, dict
    ):
        return False
    if _validate_resource_id(resource_type, resource_id):
        return False
    if resource_type == ENTITY_METADATA_RESOURCE_TYPE or (
        resource_type in AVAILABILITY_EXPOSURE_RESOURCE_TYPES
    ):
        # The registry ``id`` is a UUID; identity is the exact entity_id.
        return config.get("entity_id") == resource_id
    if resource_type == LABEL_RESOURCE_TYPE:
        return config.get("label_id") == resource_id
    if resource_type == DASHBOARD_METADATA_RESOURCE_TYPE:
        return config.get("url_path") == resource_id
    if resource_type == SCENE_CONFIGURATION_RESOURCE_TYPE:
        return config.get("config_id") == resource_id
    if resource_type == HELPER_OPTIONS_RESOURCE_TYPE:
        # A visible options dict carries no identity; only the options
        # gateway reads it, bound to the plan's exact entry.
        return False
    returned_id = config.get("id")
    if resource_type in SUPPORTED_HELPER_TYPES:
        _, object_id = _split_helper_entity_id(resource_type, resource_id)
        return returned_id == object_id
    return returned_id is None or str(returned_id) == resource_id


class ConfigurationResourceGateway:
    """Bounded REST and WebSocket adapter for the Dev14 resource allowlist."""

    def __init__(
        self,
        rest_client: HomeAssistantRestClient,
        websocket_client: HomeAssistantWebSocketClient,
    ):
        self.rest_client = rest_client
        self.websocket_client = websocket_client
        self.entity_metadata = EntityRegistryMetadataGateway(
            rest_client, websocket_client
        )
        # Set by the governance runtime: an async callable
        # ``(entity_id, current, final) -> fingerprint`` over the dependency
        # index.  Absent means the evidence cannot be rechecked, which fails
        # closed at preflight.
        self.entity_metadata_consumer_evidence: Any = None
        # HAMCP-069B: closed-vocabulary gateway; the runtime sets the fenced
        # dependency snapshot reader used to recheck disable evidence.
        self.availability_exposure = EntityAvailabilityExposureGateway(
            websocket_client
        )
        self.availability_exposure_snapshot_reader: Any = None
        # HAMCP-165: closed-vocabulary label registry gateway (list, one
        # create or update per child; delete is never sent).
        self.label_registry = LabelRegistryGateway(websocket_client)
        # HAMCP-155: the only DELETE sender; the generic ``write`` keeps
        # refusing every action other than create or update.
        from .configuration_delete import ConfigurationDeleteGateway

        self.configuration_delete = ConfigurationDeleteGateway(self)
        # HAMCP-232: the only options-flow sender (open, abort, one submit);
        # the generic get/create/update refuse the options resource type.
        self.helper_options = helper_options.HelperOptionsResourceGateway(self)
        # HAMCP-106: closed-vocabulary dashboard metadata gateway (list, one
        # update; never create, delete, content or resources).  The runtime
        # sets its ``content_reader``; absent, every read fails closed.
        self.dashboard_metadata = DashboardMetadataGateway(websocket_client)
        # HAMCP-071: closed-vocabulary scene gateway (config GET, one config
        # POST, registry and state reads; never activation, create, delete
        # or reload).  The runtime sets its ``core_runtime``; absent, every
        # write refuses before it is sent.
        self.scene_configuration = SceneConfigurationGateway(self)
        # HAMCP-329/298: the scene create gateway (absent-id POST only) and
        # the created-object delete gateway (scene DELETE under the
        # single-use permit, helper ``{type}/delete`` by object id).  Each is
        # admitted only by its own dormant profile; the runtime sets
        # ``core_runtime``.
        from .created_object_delete import CreatedObjectDeleteGateway
        from .scene_configuration import SceneCreateGateway

        self.scene_create = SceneCreateGateway(self)
        self.created_object_delete = CreatedObjectDeleteGateway(self)

    async def get(
        self, resource_type: str, resource_id: str
    ) -> dict[str, Any] | None:
        """Read one exact supported resource."""

        self._require_valid_id(resource_type, resource_id)
        if resource_type == HELPER_OPTIONS_RESOURCE_TYPE:
            raise ValueError(_HELPER_OPTIONS_GENERIC_REFUSAL)
        if resource_type == ENTITY_METADATA_RESOURCE_TYPE:
            return await self.entity_metadata.read_entry(resource_id)
        if resource_type in AVAILABILITY_EXPOSURE_RESOURCE_TYPES:
            return await self.availability_exposure.read_entry(resource_id)
        if resource_type == LABEL_RESOURCE_TYPE:
            return await self.label_registry.read_entry(resource_id)
        if resource_type == DASHBOARD_METADATA_RESOURCE_TYPE:
            return await self.dashboard_metadata.read_state(resource_id)
        if resource_type == SCENE_CONFIGURATION_RESOURCE_TYPE:
            return await self.scene_configuration.read_state(resource_id)
        if resource_type in _CONFIG_ENDPOINTS:
            value = await self.rest_client.request(
                "GET",
                _config_route(resource_type, resource_id),
                expected_statuses=frozenset({404}),
            )
            if isinstance(value, ExpectedHttpStatus) and value.status == 404:
                return None
            self._require_response_object(
                value, f"{resource_type}_config_read", resource_id
            )
            if not resource_identity_matches(
                resource_type, resource_id, value
            ):
                self._raise_malformed(
                    f"{resource_type}_config_read",
                    resource_id,
                    "identity_mismatch",
                )
            return value

        _, object_id = _split_helper_entity_id(
            resource_type, resource_id
        )
        value = await self.websocket_client.command(
            {"type": f"{resource_type}/list"}
        )
        if not isinstance(value, list):
            self._raise_malformed(
                f"{resource_type}_config_read",
                resource_id,
                "malformed_collection",
            )
        matches = [
            item
            for item in value
            if isinstance(item, dict) and item.get("id") == object_id
        ]
        if not matches:
            return None
        if len(matches) != 1:
            self._raise_malformed(
                f"{resource_type}_config_read",
                resource_id,
                "duplicate_identity",
            )
        if not resource_identity_matches(
            resource_type, resource_id, matches[0]
        ):
            self._raise_malformed(
                f"{resource_type}_config_read",
                resource_id,
                "identity_mismatch",
            )
        return matches[0]

    async def read(
        self, resource_type: str, resource_id: str
    ) -> dict[str, Any] | None:
        """Compact service-facing alias for an exact resource read."""

        return await self.get(resource_type, resource_id)

    async def create(
        self,
        resource_type: str,
        resource_id: str,
        approved_config: dict[str, Any],
    ) -> Any:
        """Create one resource using only its fixed Home Assistant operation."""

        if resource_type == HELPER_OPTIONS_RESOURCE_TYPE:
            raise ValueError(_HELPER_OPTIONS_GENERIC_REFUSAL)
        if resource_type == ENTITY_METADATA_RESOURCE_TYPE:
            raise ValueError("entity registry metadata is update-only")
        if resource_type in AVAILABILITY_EXPOSURE_RESOURCE_TYPES:
            raise ValueError("entity availability and exposure are update-only")
        if resource_type == DASHBOARD_METADATA_RESOURCE_TYPE:
            raise ValueError("dashboard metadata is update-only")
        if resource_type == SCENE_CONFIGURATION_RESOURCE_TYPE:
            raise ValueError("scene configuration is update-only")
        if resource_type in UPDATE_ONLY_HELPER_TYPES:
            raise ValueError(_update_only_helper_refusal(resource_type))
        if resource_type == LABEL_RESOURCE_TYPE:
            # ``approved_config`` is the one closed command built by the
            # strategy; the provider re-checks its shape before sending.
            return await self.label_registry.write(
                "create", resource_id, approved_config
            )
        self._require_valid(resource_type, resource_id, approved_config)
        create_identity_errors = validate_resource_create_identity(
            resource_type, resource_id, approved_config
        )
        if create_identity_errors:
            raise ValueError("; ".join(create_identity_errors))
        if resource_type in _CONFIG_ENDPOINTS:
            return await self._write_rest_configuration(
                resource_type, resource_id, approved_config
            )

        _, object_id = _split_helper_entity_id(
            resource_type, resource_id
        )
        # Storage-helper create commands generate an ID instead of accepting
        # one.  Recheck both the storage collection and the entity-state
        # namespace immediately before mutation so known storage and YAML
        # collisions stop without creating a suffixed helper.
        try:
            existing = await self.get(resource_type, resource_id)
        except Exception as exc:
            raise ConfigurationMutationNotDispatchedError(
                details={
                    "operation": f"{resource_type}_config_create",
                    "resource_id": resource_id,
                    "reason": "helper_create_preflight_unavailable",
                },
                call_not_sent=True,
            ) from exc
        if existing is not None:
            raise ConfigurationMutationNotDispatchedError(
                details={
                    "operation": f"{resource_type}_config_create",
                    "resource_id": resource_id,
                    "reason": "target_already_exists",
                },
                call_not_sent=True,
            )
        try:
            entity_state = await self.rest_client.request(
                "GET",
                rest_path("/states/{}", resource_id, kinds=("entity_id",)),
                expected_statuses=frozenset({404}),
            )
        except Exception as exc:
            raise ConfigurationMutationNotDispatchedError(
                details={
                    "operation": f"{resource_type}_config_create",
                    "resource_id": resource_id,
                    "reason": "helper_create_preflight_unavailable",
                },
                call_not_sent=True,
            ) from exc
        if not (
            isinstance(entity_state, ExpectedHttpStatus)
            and entity_state.status == 404
        ):
            raise ConfigurationMutationNotDispatchedError(
                details={
                    "operation": f"{resource_type}_config_create",
                    "resource_id": resource_id,
                    "reason": "target_entity_id_reserved",
                },
                call_not_sent=True,
            )
        mark_provider_send()  # OD-6(ii): the exact send boundary
        result = await self.websocket_client.command(
            {"type": f"{resource_type}/create", **approved_config}
        )
        self._require_response_object(
            result, f"{resource_type}_config_create", resource_id
        )
        if result.get("id") != object_id:
            unexpected_id = result.get("id")
            if (
                isinstance(unexpected_id, str)
                and 0 < len(unexpected_id) <= 128
                and all(
                    character in _HELPER_OBJECT_ID_CHARACTERS
                    for character in unexpected_id
                )
            ):
                raise ConfigurationMutationCompletedUnexpectedlyError(
                    details={
                        "operation": f"{resource_type}_config_create",
                        "resource_id": resource_id,
                        "reason": "generated_identity_mismatch",
                        "unexpected_resource_id": (
                            f"{resource_type}.{unexpected_id}"
                        ),
                        "orphan_risk": True,
                        "provider_response_received": True,
                    }
                )
            raise HomeAssistantApiError(
                details={
                    "operation": f"{resource_type}_config_create",
                    "resource_id": resource_id,
                    "reason": "generated_identity_mismatch",
                    "provider_response_received": True,
                    "unexpected_resource_id": (
                        f"{resource_type}.{unexpected_id}"
                        if isinstance(unexpected_id, str)
                        else "unknown"
                    ),
                    "orphan_risk": True,
                }
            )
        return result

    async def update(
        self,
        resource_type: str,
        resource_id: str,
        approved_config: dict[str, Any],
    ) -> Any:
        """Replace one resource with the exact approved configuration."""

        if resource_type == HELPER_OPTIONS_RESOURCE_TYPE:
            raise ValueError(_HELPER_OPTIONS_GENERIC_REFUSAL)
        if resource_type == ENTITY_METADATA_RESOURCE_TYPE:
            # ``approved_config`` is the closed touched-field body produced by
            # the entity strategy, never a full entry.  The provider re-checks
            # the allowlist before sending.
            validate_entity_id(resource_id)
            if not isinstance(approved_config, dict) or not set(
                approved_config
            ) <= set(ENTITY_METADATA_MANAGED_FIELDS):
                raise ConfigurationMutationNotDispatchedError(
                    details={
                        "operation": "entity_registry_metadata_update",
                        "resource_id": resource_id,
                        "reason": "closed_payload_violation",
                    },
                    call_not_sent=True,
                )
            return await self.entity_metadata.update(
                resource_id,
                {
                    "type": "config/entity_registry/update",
                    "entity_id": resource_id,
                    **approved_config,
                },
            )
        if resource_type in AVAILABILITY_EXPOSURE_RESOURCE_TYPES:
            # ``approved_config`` is the one closed command built by the
            # strategy; the provider re-checks its shape before sending.
            return await self.availability_exposure.update(
                resource_type, resource_id, approved_config
            )
        if resource_type == LABEL_RESOURCE_TYPE:
            return await self.label_registry.write(
                "update", resource_id, approved_config
            )
        if resource_type == DASHBOARD_METADATA_RESOURCE_TYPE:
            # ``approved_config`` is the one closed command built by the
            # strategy; the provider re-checks its shape before sending.
            return await self.dashboard_metadata.write(resource_id, approved_config)
        if resource_type == SCENE_CONFIGURATION_RESOURCE_TYPE:
            # ``approved_config`` is the one closed POST built by the
            # strategy; the provider re-checks its shape before sending.
            return await self.scene_configuration.write(resource_id, approved_config)
        self._require_valid(resource_type, resource_id, approved_config)
        if resource_type in _CONFIG_ENDPOINTS:
            return await self._write_rest_configuration(
                resource_type, resource_id, approved_config
            )

        _, object_id = _split_helper_entity_id(
            resource_type, resource_id
        )
        id_field = _HELPER_ID_FIELDS[resource_type]
        mark_provider_send()  # OD-6(ii): the exact send boundary
        result = await self.websocket_client.command(
            {
                "type": f"{resource_type}/update",
                id_field: object_id,
                **approved_config,
            }
        )
        self._require_response_object(
            result, f"{resource_type}_config_update", resource_id
        )
        if result.get("id") != object_id:
            self._raise_malformed(
                f"{resource_type}_config_update",
                resource_id,
                "identity_mismatch",
            )
        return result

    async def write(
        self,
        action: str,
        resource_type: str,
        resource_id: str,
        approved_config: dict[str, Any],
    ) -> Any:
        """Compact service-facing mutation with a closed action vocabulary."""

        if action == "create":
            return await self.create(
                resource_type, resource_id, approved_config
            )
        if action == "update":
            return await self.update(
                resource_type, resource_id, approved_config
            )
        raise ValueError("action must be create or update")

    async def entity_metadata_preflight_evidence(
        self,
        resource_id: str,
        current: dict[str, Any],
        proposed: dict[str, Any],
    ) -> tuple[str, ...]:
        """Recheck an entity plan's bound references and consumer evidence.

        Returns bounded rejection codes; an empty tuple means the bound
        evidence still holds.  Authorization failure is reported distinctly.
        """

        validate_entity_id(resource_id)
        bindings = proposed.get(ENTITY_METADATA_BINDINGS_KEY)
        if not isinstance(bindings, dict):
            return ("plan_bindings_invalid",)
        try:
            definitions = await self.entity_metadata.reference_definitions(
                bound_reference_ids(current, proposed)
            )
        except AuthorizationError:
            return ("permission_failure",)
        except Exception:
            return ("reference_definitions_unavailable",)
        if definitions != bindings.get("reference_definitions"):
            return ("stale_reference_definition",)
        evidence = self.entity_metadata_consumer_evidence
        if evidence is None:
            return ("dependency_evidence_unavailable",)
        try:
            fingerprint = await evidence(resource_id, current, proposed)
        except AuthorizationError:
            return ("permission_failure",)
        except Exception:
            return ("dependency_evidence_unavailable",)
        if fingerprint != bindings.get("consumer_evidence_fingerprint"):
            return ("dependency_evidence_changed",)
        return ()

    async def availability_exposure_preflight_evidence(
        self,
        resource_id: str,
        current: dict[str, Any],
        proposed: dict[str, Any],
    ) -> tuple[str, ...]:
        """Recheck a 069B child's bound config-entry and consumer evidence.

        Returns bounded rejection codes; an empty tuple means the bound
        evidence still holds.  Nothing is written.
        """

        from .entity_availability_exposure_planning import (
            config_entry_evidence,
            consumer_fingerprint,
            read_consumer_evidence,
            Refusal,
        )

        validate_entity_id(resource_id)
        bindings = proposed.get(availability_exposure.BINDINGS_KEY)
        if not isinstance(bindings, dict):
            return ("plan_bindings_invalid",)
        operation = bindings.get("operation")
        if operation == "enable":
            try:
                evidence = await config_entry_evidence(
                    self.availability_exposure, current
                )
            except (AuthorizationError, Refusal):
                return ("permission_failure",)
            except Exception:
                return ("config_entry_evidence_unavailable",)
            if evidence != bindings.get("config_entry"):
                return ("config_entry_evidence_changed",)
        consumers = None
        if operation == "disable":
            reader = self.availability_exposure_snapshot_reader
            if reader is None:
                return ("dependency_evidence_unavailable",)
            try:
                consumers = await read_consumer_evidence(
                    reader, resource_id, fenced=True
                )
            except AuthorizationError:
                return ("permission_failure",)
            except Exception:
                return ("dependency_evidence_unavailable",)
        if consumer_fingerprint(operation, consumers) != bindings.get(
            "consumer_evidence_fingerprint"
        ):
            return ("dependency_evidence_changed",)
        return ()

    async def label_preflight_evidence(
        self,
        resource_id: str,
        current: dict[str, Any] | None,
        proposed: dict[str, Any],
    ) -> tuple[str, ...]:
        """Recheck a label child's bound namespace immediately before dispatch.

        The fingerprint covers every ``(label_id, normalized name)`` pair, so
        any label created, renamed or deleted since planning (by Home
        Assistant or anyone else) refuses before the write.  The target is
        judged from the same final read (HAMCP-165 review1 M3): an update
        target whose exact state differs from its bound baseline, or a
        create target that now exists, refuses ``stale_target_state`` and is
        never overwritten.  Nothing is written; an empty tuple means the
        binding still holds.
        """

        bindings = (
            proposed.get(label_registry.BINDINGS_KEY)
            if isinstance(proposed, dict)
            else None
        )
        if label_registry.bindings_errors(bindings):
            return ("plan_bindings_invalid",)
        if (current is None) != (bindings["operation"] == "create"):
            return ("plan_bindings_invalid",)
        try:
            snapshot = await self.label_registry.namespace()
            observed = snapshot.entries.get(resource_id)
            target_changed = resource_fingerprint(
                label_registry.LABEL_RESOURCE_TYPE, observed
            ) != resource_fingerprint(label_registry.LABEL_RESOURCE_TYPE, current)
        except AuthorizationError:
            return ("permission_failure",)
        except Exception:
            return ("label_namespace_unavailable",)
        if target_changed:
            return ("stale_target_state",)
        if snapshot.fingerprint != bindings["namespace_fingerprint"]:
            return (label_registry.NAMESPACE_CHANGED,)
        return ()

    async def dashboard_metadata_preflight_evidence(
        self,
        resource_id: str,
        current: dict[str, Any] | None,
        proposed: dict[str, Any],
    ) -> tuple[str, ...]:
        """Recheck the bound metadata row and content immediately before dispatch.

        The target is judged from one fresh read: any field, identity or
        content fingerprint that differs from the plan's bound state refuses
        ``stale_target_state`` and is never overwritten.  Nothing is written;
        an empty tuple means the binding still holds.
        """

        if current is None or dashboard_metadata.state_errors(resource_id, current):
            return ("plan_bindings_invalid",)
        if dashboard_metadata.proposed_errors(resource_id, proposed):
            return ("plan_bindings_invalid",)
        try:
            observed = await self.dashboard_metadata.read_state(resource_id)
        except AuthorizationError:
            return ("permission_failure",)
        except Exception:
            return ("dashboard_metadata_unavailable",)
        if observed is None:
            return ("stale_target_state",)
        if dashboard_metadata.normalize_state(observed) != (
            dashboard_metadata.normalize_state(current)
        ):
            return ("stale_target_state",)
        return ()

    async def scene_configuration_preflight_evidence(
        self,
        resource_id: str,
        current: dict[str, Any] | None,
        proposed: dict[str, Any],
    ) -> tuple[str, ...]:
        """Recheck the bound scene immediately before the one POST.

        The target is judged from one fresh read: a scene that no longer
        exists (POST would create it), or whose stored configuration,
        or registry identity differs from the plan's bound state,
        refuses ``stale_target_state`` and is never overwritten.  Nothing is
        written; an empty tuple means the binding still holds.
        """

        if current is None or scene_configuration.state_errors(resource_id, current):
            return ("plan_bindings_invalid",)
        if scene_configuration.proposed_errors(resource_id, proposed):
            return ("plan_bindings_invalid",)
        try:
            observed = await self.scene_configuration.read_state(resource_id)
        except AuthorizationError:
            return ("permission_failure",)
        except scene_configuration.SceneConfigurationContractError:
            return ("stale_target_state",)
        except Exception:
            return ("scene_configuration_unavailable",)
        if observed is None:
            return ("stale_target_state",)
        if not scene_configuration.exactly_equal(
            scene_configuration.normalize_state(observed),
            scene_configuration.normalize_state(current),
        ):
            return ("stale_target_state",)
        return ()

    async def validate(self) -> Any:
        """Run Home Assistant's bounded full configuration check."""

        return await self.rest_client.request(
            "POST", rest_path("/config/core/check_config")
        )

    async def validate_all(self) -> Any:
        """Compact service-facing alias for the full configuration check."""

        return await self.validate()

    async def _write_rest_configuration(
        self,
        resource_type: str,
        resource_id: str,
        approved_config: dict[str, Any],
    ) -> Any:
        try:
            path = _config_route(resource_type, resource_id)
        except UnsafeRequestPathError as exc:
            raise ConfigurationMutationNotDispatchedError(
                details={
                    "operation": f"{resource_type}_configuration_write",
                    "reason": "invalid_identifier",
                    "provider_response_received": False,
                },
                call_not_sent=True,
            ) from exc
        if resource_type in {"automation", "script"}:
            # HAMCP-209/HAMCP-212: verify loaded against stored until the
            # reload lands.
            from ..dependency import DEPENDENCY_ANALYSIS

            if resource_type == "automation":
                DEPENDENCY_ANALYSIS.note_automation_write(resource_id)
            else:
                DEPENDENCY_ANALYSIS.note_script_write(resource_id)
        try:
            mark_provider_send()  # OD-6(ii): the exact send boundary
            return await self.rest_client.request(
                "POST",
                path,
                body=configuration_write_config(
                    resource_type, approved_config
                ),
            )
        except HomeAssistantApiError as exc:
            details = exc.details if isinstance(exc.details, dict) else {}
            status = details.get("status")
            if type(status) is int and 400 <= status < 500:
                raise ConfigurationMutationNotDispatchedError(
                    details={
                        "operation": (
                            f"{resource_type}_configuration_write"
                        ),
                        "resource_id": resource_id,
                        "reason": "configuration_write_rejected",
                        "provider_status": status,
                        "provider_response_received": True,
                        **carried_provider_reason(details),
                    }
                ) from exc
            raise

    @staticmethod
    def _require_response_object(
        value: Any, operation: str, resource_id: str
    ) -> None:
        if not isinstance(value, dict):
            ConfigurationResourceGateway._raise_malformed(
                operation, resource_id, "malformed_response"
            )

    @staticmethod
    def _raise_malformed(
        operation: str, resource_id: str, reason: str
    ) -> None:
        raise HomeAssistantApiError(
            details={
                "operation": operation,
                "resource_id": resource_id,
                "reason": reason,
                "provider_response_received": True,
            }
        )

    @staticmethod
    def _require_valid_id(resource_type: str, resource_id: str) -> None:
        errors = _validate_resource_id(resource_type, resource_id)
        if errors:
            raise ValueError("; ".join(errors))

    @staticmethod
    def _require_valid(
        resource_type: str,
        resource_id: str,
        config: Any,
    ) -> None:
        valid, errors, _ = validate_resource(
            resource_type, resource_id, config
        )
        if not valid:
            raise ValueError("; ".join(errors))


def _require_supported_type(resource_type: str) -> None:
    if resource_type not in SUPPORTED_RESOURCE_TYPES:
        raise ValueError(
            "resource_type is not supported for governed configuration writes"
        )


def _validate_resource_id(
    resource_type: str, resource_id: Any
) -> list[str]:
    if resource_type not in SUPPORTED_RESOURCE_TYPES:
        return [
            "resource_type is not supported for governed configuration writes"
        ]
    if resource_type == ENTITY_METADATA_RESOURCE_TYPE:
        try:
            validate_entity_id(resource_id)
        except ValueError:
            return ["entity_registry_metadata resource_id must be an entity_id"]
        return []
    if resource_type in AVAILABILITY_EXPOSURE_RESOURCE_TYPES:
        try:
            validate_entity_id(resource_id)
        except ValueError:
            return [f"{resource_type} resource_id must be an entity_id"]
        return []
    if resource_type == LABEL_RESOURCE_TYPE:
        if not isinstance(resource_id, str) or not (
            label_registry.LABEL_ID_PATTERN.fullmatch(resource_id)
        ):
            return ["label_registry_entry resource_id must be a label_id"]
        return []
    if resource_type == HELPER_OPTIONS_RESOURCE_TYPE:
        if not isinstance(resource_id, str) or not (
            helper_options.ENTRY_ID_PATTERN.fullmatch(resource_id)
        ):
            return [f"{resource_type} resource_id must be a config entry id"]
        return []
    if resource_type == DASHBOARD_METADATA_RESOURCE_TYPE:
        if not dashboard_metadata.url_path_valid(resource_id):
            return [f"{resource_type} resource_id must be a dashboard url_path"]
        return []
    if resource_type == SCENE_CONFIGURATION_RESOURCE_TYPE:
        if not scene_configuration.config_id_valid(resource_id):
            return [f"{resource_type} resource_id must be a scene config id"]
        return []
    if resource_type == "automation":
        valid, errors, _ = validate_automation(
            resource_id, {"trigger": [], "action": []}
        )
        return [
            error
            for error in errors
            if error.startswith("automation_id ")
        ]
    if not isinstance(resource_id, str):
        return ["resource_id must be a string"]
    if resource_type == "script":
        if not _bounded_identifier(
            resource_id, _SCRIPT_ID_CHARACTERS
        ):
            return [
                "script resource_id must contain only lowercase letters, "
                "numbers, or underscores"
            ]
        if resource_id in _RESERVED_SCRIPT_IDS:
            return ["script resource_id is reserved by Home Assistant"]
        return []
    try:
        _split_helper_entity_id(resource_type, resource_id)
    except ValueError as exc:
        return [str(exc)]
    return []


def _split_helper_entity_id(
    helper_type: str, entity_id: str
) -> tuple[str, str]:
    if helper_type not in SUPPORTED_HELPER_TYPES:
        raise ValueError(
            "helper type is not supported for governed configuration writes"
        )
    if not isinstance(entity_id, str):
        raise ValueError("helper resource_id must be a full entity ID")
    domain, separator, object_id = entity_id.partition(".")
    if (
        separator != "."
        or domain != helper_type
        or not _bounded_identifier(
            object_id, _HELPER_OBJECT_ID_CHARACTERS
        )
    ):
        raise ValueError(
            f"{helper_type} resource_id must be a full {helper_type} entity ID"
        )
    return domain, object_id


def _bounded_identifier(
    value: str, allowed_characters: frozenset[str]
) -> bool:
    return bool(
        value
        and len(value) <= 128
        and all(character in allowed_characters for character in value)
    )


def _registry_category_error(value: Any) -> str | None:
    if value is None:
        return None
    if not (
        isinstance(value, str)
        and value
        and value == value.strip()
        and len(value) <= 128
    ):
        return (
            "category metadata must be null or a non-empty string of at "
            "most 128 characters"
        )
    return None


def _validate_script(config: dict[str, Any]) -> list[str]:
    errors = _unknown_field_errors(config, _SCRIPT_FIELDS, "script")
    sequence = config.get("sequence")
    if (
        not isinstance(sequence, list)
        or not sequence
        or any(not isinstance(action, dict) for action in sequence)
    ):
        errors.append("script sequence must be a non-empty list of actions")
    mode = config.get("mode", "single")
    if mode not in _SCRIPT_MODES:
        errors.append(
            "script mode must be single, restart, queued, or parallel"
        )
    if "max" in config:
        maximum = config["max"]
        if (
            not _is_number(maximum)
            or not float(maximum).is_integer()
            or not 1 <= maximum <= 1000
        ):
            errors.append("script max must be an integer from 1 to 1000")
        if mode not in {"queued", "parallel"}:
            errors.append(
                "script max is supported only for queued or parallel mode"
            )
    if (
        "max_exceeded" in config
        and config["max_exceeded"] not in _LOG_LEVELS
    ):
        errors.append("script max_exceeded must be a supported log level")
    for field in ("fields", "variables"):
        if field in config and not isinstance(config[field], dict):
            errors.append(f"script {field} must be an object")
    if "trace" in config and not isinstance(config["trace"], dict):
        errors.append("script trace must be an object")
    errors.extend(_validate_optional_text(config, "alias", "script", 255))
    errors.extend(
        _validate_optional_text(config, "description", "script", 4096)
    )
    errors.extend(_validate_optional_icon(config, "script"))
    return errors


def _validate_input_boolean(config: dict[str, Any]) -> list[str]:
    errors = _unknown_field_errors(
        config, _INPUT_BOOLEAN_FIELDS, "input_boolean"
    )
    errors.extend(_validate_required_name(config, "input_boolean"))
    if "initial" in config and not isinstance(config["initial"], bool):
        errors.append("input_boolean initial must be a boolean")
    errors.extend(_validate_helper_icon(config, "input_boolean"))
    return errors


def _validate_input_number(config: dict[str, Any]) -> list[str]:
    errors = _unknown_field_errors(
        config, _INPUT_NUMBER_FIELDS, "input_number"
    )
    errors.extend(_validate_required_name(config, "input_number"))
    for field in ("min", "max", "step"):
        if field not in config or not _is_number(config.get(field)):
            errors.append(f"input_number {field} must be a finite number")
    minimum = config.get("min")
    maximum = config.get("max")
    step = config.get("step")
    if _is_number(minimum) and _is_number(maximum) and minimum >= maximum:
        errors.append("input_number min must be less than max")
    if _is_number(step) and step <= 0:
        errors.append("input_number step must be greater than zero")
    elif _is_number(step) and step < 1e-9:
        # Release 2.12.0 B1a: Core's step schema is Range(min=1e-9).
        errors.append("input_number step must be at least 0.000000001")
    if (
        _is_number(minimum)
        and _is_number(maximum)
        and _is_number(step)
        and step > maximum - minimum
    ):
        errors.append("input_number step must not exceed its range")
    mode = config.get("mode")
    # Release 2.12.0 B1a: a list or mapping mode is refused, not a TypeError.
    if not isinstance(mode, str) or mode not in _INPUT_NUMBER_MODES:
        errors.append("input_number mode must be box or slider")
    if "initial" in config:
        initial = config["initial"]
        if not _is_number(initial):
            errors.append("input_number initial must be a finite number")
        elif (
            _is_number(minimum)
            and _is_number(maximum)
            and not minimum <= initial <= maximum
        ):
            errors.append("input_number initial must be within min and max")
    errors.extend(_validate_helper_icon(config, "input_number"))
    errors.extend(
        _validate_optional_text(
            config,
            "unit_of_measurement",
            "input_number",
            255,
        )
    )
    if "device_class" in config:
        errors.extend(_validate_number_device_class(config))
    return errors


def _validate_number_device_class(config: dict[str, Any]) -> list[str]:
    """J-6: accept only a class and unit pair Core stores unchanged."""

    device_class = config["device_class"]
    if (
        not isinstance(device_class, str)
        or device_class not in _NUMBER_DEVICE_CLASS_UNITS
    ):
        return [
            "input_number device_class must be a number device class Home "
            "Assistant supports, in lower case"
        ]
    units = _NUMBER_DEVICE_CLASS_UNITS[device_class]
    if units is None:
        return []
    unit = config.get("unit_of_measurement")
    if not (unit is None or isinstance(unit, str)) or unit not in units:
        return [
            "input_number unit_of_measurement must be a unit Home Assistant "
            "accepts for this device_class"
        ]
    return []


def _update_only_helper_refusal(resource_type: str) -> str:
    return (
        f"{resource_type} is update-only; governed creation is not supported"
    )


def _validate_update_only_helper(
    resource_type: str, config: dict[str, Any]
) -> list[str]:
    """Accept only a proposal Core stores unchanged (HAMCP-346).

    Never looser than Core and never waived.  Engineering's narrower rules
    for new values live in ``storage_helper_stricter_findings``.
    """

    errors = _unknown_field_errors(
        config, _STORAGE_HELPER_FIELDS[resource_type], resource_type
    )
    name = config.get("name")
    if resource_type == "timer":
        if not isinstance(name, str):
            errors.append("timer name must be a string")
    elif not isinstance(name, str) or not name:
        errors.append(f"{resource_type} name must be a non-empty string")
    if "icon" in config:
        icon = config["icon"]
        if not isinstance(icon, str) or ":" not in icon:
            errors.append(f"{resource_type} icon must be a prefix:name string")
    for field in sorted(_STORAGE_HELPER_CORE_DEFAULTS[resource_type]):
        if field not in config:
            errors.append(
                f"{resource_type} {field} is required; Home Assistant would "
                "otherwise store its default"
            )
    if resource_type == "timer":
        errors.extend(_validate_timer(config))
    elif resource_type == "counter":
        errors.extend(_validate_counter(config))
    elif resource_type == "input_select":
        errors.extend(_validate_input_select(config))
    elif resource_type == "input_text":
        errors.extend(_validate_input_text(config))
    elif resource_type == "input_datetime":
        errors.extend(_validate_input_datetime(config))
    elif resource_type != "input_button":
        errors.append(
            "resource_type is not supported for governed configuration writes"
        )
    return errors


def _timer_duration_hours(value: Any) -> int | None:
    """Return the hours of a stored-form duration, or ``None``."""

    if not isinstance(value, str):
        return None
    match = _TIMER_DURATION.fullmatch(value)
    if match is None or len(match.group(1)) > 11:
        return None
    hours = int(match.group(1))
    return hours if hours <= _TIMER_CORE_MAX_HOURS else None


def _validate_timer(config: dict[str, Any]) -> list[str]:
    errors: list[str] = []
    if "duration" in config and _timer_duration_hours(config["duration"]) is None:
        errors.append(
            "timer duration must be the stored H:MM:SS form, such as 0:05:00"
        )
    if "restore" in config and not isinstance(config["restore"], bool):
        errors.append("timer restore must be a boolean")
    return errors


def _plain_int(value: Any) -> bool:
    return type(value) is int


def _validate_counter(config: dict[str, Any]) -> list[str]:
    errors: list[str] = []
    if "initial" in config and not _plain_int(config["initial"]):
        errors.append("counter initial must be an integer")
    for field in ("maximum", "minimum"):
        if (
            field in config
            and config[field] is not None
            and not _plain_int(config[field])
        ):
            errors.append(f"counter {field} must be an integer or null")
    if "step" in config and not (
        _plain_int(config["step"]) and config["step"] >= 0
    ):
        errors.append("counter step must be a non-negative integer")
    if "restore" in config and not isinstance(config["restore"], bool):
        errors.append("counter restore must be a boolean")
    return errors


def _validate_input_select(config: dict[str, Any]) -> list[str]:
    errors: list[str] = []
    options = config.get("options")
    options_valid = (
        isinstance(options, list)
        and bool(options)
        and all(isinstance(option, str) for option in options)
        and len(set(options)) == len(options)
    )
    if not options_valid:
        errors.append(
            "input_select options must be a non-empty list of unique strings"
        )
    if "initial" in config:
        initial = config["initial"]
        if not isinstance(initial, str):
            errors.append("input_select initial must be a string")
        elif options_valid and initial not in options:
            errors.append("input_select initial must be one of its options")
    return errors


def _validate_input_text(config: dict[str, Any]) -> list[str]:
    # No message here may quote a value: ``initial`` is shown to clients as
    # presence and length only (J-5).
    errors: list[str] = []
    minimum = config.get("min")
    maximum = config.get("max")
    minimum_valid = (
        _plain_int(minimum) and 0 <= minimum <= _INPUT_TEXT_MAX_LENGTH
    )
    maximum_valid = (
        _plain_int(maximum) and 1 <= maximum <= _INPUT_TEXT_MAX_LENGTH
    )
    if "min" in config and not minimum_valid:
        errors.append("input_text min must be an integer from 0 to 255")
    if "max" in config and not maximum_valid:
        errors.append("input_text max must be an integer from 1 to 255")
    if minimum_valid and maximum_valid and minimum > maximum:
        errors.append("input_text min must not exceed max")
    if "initial" in config:
        initial = config["initial"]
        if not isinstance(initial, str):
            errors.append("input_text initial must be a string")
        elif (
            minimum_valid
            and maximum_valid
            and not minimum <= len(initial) <= maximum
        ):
            errors.append(
                "input_text initial length must be within min and max"
            )
    for field in ("pattern", "unit_of_measurement"):
        if field in config and not isinstance(config[field], str):
            errors.append(f"input_text {field} must be a string")
    if "mode" in config:
        mode = config["mode"]
        if not isinstance(mode, str) or mode not in _INPUT_TEXT_MODES:
            errors.append("input_text mode must be text or password")
    return errors


def _validate_input_datetime(config: dict[str, Any]) -> list[str]:
    errors: list[str] = []
    for field in ("has_date", "has_time"):
        if field in config and not isinstance(config[field], bool):
            errors.append(f"input_datetime {field} must be a boolean")
    if config.get("has_date") is False and config.get("has_time") is False:
        errors.append("input_datetime needs has_date or has_time")
    if "initial" in config and not isinstance(config["initial"], str):
        errors.append("input_datetime initial must be a string")
    return errors


# HAMCP-346 design section 4, with Josh's R1 (2026-11-28): Engineering
# refuses a value Core accepts only where that value demonstrably breaks the
# helper, or where Engineering cannot confirm it does not.  Each rule refuses
# a new value only; a value carried from the stored item is kept and
# disclosed.  The refusal quotes ``effect`` and ``accepts``.
_ALL_UPDATE_ONLY = tuple(sorted(UPDATE_ONLY_HELPER_TYPES))
STORAGE_HELPER_STRICTER_RULES: dict[str, dict[str, Any]] = {
    "timer_duration_max_hours": {
        "types": ("timer",),
        "fields": ("duration",),
        "effect": (
            "starting a timer this long can fail with an overflow error, "
            "because it would end after the year 9999"
        ),
        "accepts": "a duration of at most 50000000 whole hours, as H:MM:SS",
    },
    "input_select_option_max_length": {
        "types": ("input_select",),
        "fields": ("options",),
        "effect": (
            "selecting an option longer than 255 characters fails and the "
            "helper's state falls back to unknown"
        ),
        "accepts": "options of at most 255 characters each",
    },
    "input_text_pattern_compiles": {
        "types": ("input_text",),
        "fields": ("pattern",),
        "effect": (
            "Home Assistant cannot compile this pattern, so every later "
            "change of the text fails"
        ),
        "accepts": "a regular expression that Python's re module compiles",
    },
    "input_text_pattern_max_length": {
        "types": ("input_text",),
        "fields": ("pattern",),
        "effect": (
            "a pattern longer than 255 characters is too long for "
            "Engineering to confirm it compiles"
        ),
        "accepts": "a pattern of at most 255 characters",
    },
    "input_datetime_initial_readable": {
        "types": ("input_datetime",),
        "fields": ("has_date", "has_time", "initial"),
        "effect": (
            "Engineering cannot confirm Home Assistant reads this initial "
            "value for the chosen date and time parts, and a value it "
            "cannot read stops the helper from loading"
        ),
        "accepts": (
            "initial as YYYY-MM-DD HH:MM:SS with both has_date and "
            "has_time, YYYY-MM-DD with has_date only, or HH:MM:SS with "
            "has_time only, or another spelling Engineering confirms Home "
            "Assistant reads; omit initial to clear it"
        ),
    },
    "counter_step_positive": {
        "types": ("counter",),
        "fields": ("step",),
        "effect": (
            "a step of 0 makes every counter.set_value call fail with a "
            "division by zero"
        ),
        "accepts": "a step of 1 or more",
    },
    # Core's counter/entity.py: set_value refuses any value above the
    # maximum or below the minimum, so with the minimum above the maximum
    # it refuses every value; and compute_next_state clamps to the minimum
    # and then the maximum, so every other change ends at the maximum.
    "counter_minimum_not_above_maximum": {
        "types": ("counter",),
        "fields": ("maximum", "minimum"),
        "effect": (
            "a minimum above the maximum makes every counter.set_value call "
            "fail, and every increment, decrement and reset ends at the "
            "maximum"
        ),
        "accepts": (
            "a minimum no greater than the maximum, or a null minimum or "
            "maximum"
        ),
    },
    "counter_integer_64_bit": {
        "types": ("counter",),
        "fields": ("initial", "maximum", "minimum", "step"),
        "effect": (
            "Home Assistant cannot save a number outside the 64-bit range "
            "to its store"
        ),
        "accepts": (
            "integers from -9223372036854775808 to 18446744073709551615 "
            "for initial, minimum, maximum and step"
        ),
    },
}
# Values Core accepts that only cost usability (R1): the owner can still set
# them, and the plan says what follows.  A value carried from the stored
# item gives no warning.  ``warning`` is the plan's text, or ``None`` where
# the text depends on the value.
STORAGE_HELPER_PLAN_WARNINGS: dict[str, dict[str, Any]] = {
    "name_not_blank": {
        "types": _ALL_UPDATE_ONLY,
        "fields": ("name",),
        "warning": (
            "{helper_type} name is blank: this helper will have no visible "
            "name in lists and pickers."
        ),
    },
    "name_max_length": {
        "types": _ALL_UPDATE_ONLY,
        "fields": ("name",),
        "warning": (
            "{helper_type} name is longer than 255 characters: it may not "
            "fit in lists, pickers or the approval page."
        ),
    },
    "icon_max_length": {
        "types": _ALL_UPDATE_ONLY,
        "fields": ("icon",),
        "warning": (
            "{helper_type} icon is longer than 255 characters: no icon set "
            "names an icon this long, so the helper may show no icon."
        ),
    },
    "timer_duration_years": {
        "types": ("timer",),
        "fields": ("duration",),
        "warning": None,
    },
    "input_select_option_not_empty": {
        "types": ("input_select",),
        "fields": ("options",),
        "warning": (
            "input_select has an empty option: it shows as a blank choice."
        ),
    },
    "input_datetime_initial_spelling": {
        "types": ("input_datetime",),
        "fields": ("has_date", "has_time", "initial"),
        "warning": None,
    },
    "counter_initial_within_bounds": {
        "types": ("counter",),
        "fields": ("initial", "maximum", "minimum"),
        "warning": (
            "counter initial is outside its minimum and maximum: after a "
            "start without a restored value the counter shows its initial "
            "value, outside its own limits, and a reset moves it to the "
            "nearest limit."
        ),
    },
    "counter_integer_browser_exact": {
        "types": ("counter",),
        "fields": ("initial", "maximum", "minimum", "step"),
        "warning": (
            "counter {field} is beyond 9007199254740991 in size: a browser "
            "shows it rounded, and saving this helper from the Home "
            "Assistant UI can write the rounded value back."
        ),
    },
}
# Rules judged one field at a time, so one carried field never waives the
# rule for another.
_PER_FIELD_RULES = frozenset(
    {"counter_integer_64_bit", "counter_integer_browser_exact"}
)
# The stored form of ``initial`` for each allowed pair of (has_date,
# has_time), with a made-up example and the other spellings Engineering
# confirms Core reads; Core refuses the pair (False, False).
_INPUT_DATETIME_INITIAL_FORMS = {
    (True, True): (
        "has_date and has_time",
        "YYYY-MM-DD HH:MM:SS",
        "2000-01-02 03:04:05",
        "a T in place of the space, a one-digit month, day, hour, minute "
        "or second, no seconds, a fraction of a second after the seconds, "
        "and an offset at the end as Z, +HH, +HHMM or +HH:MM (or with -)",
    ),
    (True, False): (
        "has_date only",
        "YYYY-MM-DD",
        "2000-01-02",
        "a one-digit month or day",
    ),
    (False, True): (
        "has_time only",
        "HH:MM:SS",
        "03:04:05",
        "one-digit parts, and HH:MM without seconds",
    ),
}
_KEPT_AS_STORED = "kept as stored; outside Engineering's rule for new values"
_RESTORED_AS_STORED = (
    "restored as previously stored; outside Engineering's rule for new values"
)


def storage_helper_core_defaults(resource_type: str) -> dict[str, Any]:
    """Return the fields Core defaults for one HAMCP-346 type, with defaults."""

    return dict(_STORAGE_HELPER_CORE_DEFAULTS[resource_type])


STORAGE_HELPER_UNRECOGNIZED_FIELD_WARNING = (
    "The stored item has a field Engineering does not recognize ({fields}). "
    "Home Assistant replaces the whole item, so this update removes it, and "
    "an undo of this plan cannot restore it."
)
STORAGE_HELPER_UNRECOGNIZED_FIELD_UNDO = (
    "The captured item has a field Engineering does not recognize "
    "({fields}). The source plan's update removed it from Home Assistant, "
    "as that plan warned, so this undo cannot restore it."
)
_UNRECOGNIZED_FIELD_NAMES_SHOWN = 8
_UNRECOGNIZED_FIELD_NAME_LENGTH = 64


def storage_helper_unrecognized_fields(
    resource_type: str, stored: Any
) -> str | None:
    """Name the stored fields a HAMCP-346 update cannot carry, or ``None``.

    Only names are returned, never values, and they are bounded: at most
    eight names of at most 64 characters, then a count of the rest.
    """

    if resource_type not in UPDATE_ONLY_HELPER_TYPES:
        raise ValueError("resource_type is not a storage-helper update type")
    if not isinstance(stored, dict):
        return None
    unknown = sorted(
        str(field)
        for field in set(stored) - _STORAGE_HELPER_FIELDS[resource_type]
        if field != "id"
    )
    if not unknown:
        return None
    shown = [
        name[:_UNRECOGNIZED_FIELD_NAME_LENGTH]
        for name in unknown[:_UNRECOGNIZED_FIELD_NAMES_SHOWN]
    ]
    rest = len(unknown) - len(shown)
    return ", ".join(shown) + (f", and {rest} more" if rest else "")


def storage_helper_restore_proposal(
    resource_type: str, captured: dict[str, Any]
) -> tuple[dict[str, Any], list[str]]:
    """Build the whole-item proposal that restores a captured stored item.

    Core fills its default for every defaulted field an update omits, so an
    item stored without one cannot be put back byte for byte.  The proposal
    states Core's default for each such field; the second value names them
    so the undo plan can say so.
    """

    proposal = {key: value for key, value in captured.items() if key != "id"}
    filled: list[str] = []
    for field, default in sorted(
        _STORAGE_HELPER_CORE_DEFAULTS[resource_type].items()
    ):
        if field not in proposal:
            proposal[field] = default
            filled.append(field)
    return proposal, filled


def storage_helper_stricter_findings(
    resource_type: str,
    proposed: Any,
    baseline: dict[str, Any] | None,
    *,
    restoring: bool = False,
) -> tuple[list[str], list[dict[str, Any]], list[dict[str, Any]]]:
    """Judge one HAMCP-346 proposal against Engineering's stricter rules.

    ``baseline`` is the stored item the plan read, or for an undo the item
    it restores; ``None`` waives nothing.  A rule is waived when every field
    it reads is carried from the baseline exactly, and each waiver is
    returned so the plan can disclose it.  Core's own rules are checked
    first and are never waived.  Returns ``(errors, kept, warnings)``; a
    warning names a new value Core accepts that only costs usability, and
    a refused proposal has none.
    """

    if resource_type not in UPDATE_ONLY_HELPER_TYPES:
        raise ValueError(
            "resource_type has no stricter storage-helper rules"
        )
    if not isinstance(proposed, dict) or not _mapping_keys_are_strings(
        proposed
    ):
        return ["proposed_config must be an object with string keys"], [], []
    core_errors = _validate_update_only_helper(resource_type, proposed)
    if core_errors:
        return _deduplicate(core_errors), [], []
    if baseline is not None and not isinstance(baseline, dict):
        raise TypeError("baseline must be an object or null")
    stored = (
        None
        if baseline is None
        else {key: value for key, value in baseline.items() if key != "id"}
    )
    errors: list[str] = []
    kept: list[dict[str, Any]] = []
    for rule_id, fields in _rule_instances(
        STORAGE_HELPER_STRICTER_RULES, resource_type, proposed
    ):
        if _stricter_rule_holds(rule_id, fields, proposed):
            continue
        if stored is not None and _rule_carried(
            resource_type, rule_id, fields, proposed, stored
        ):
            kept.append(
                {
                    "fields": list(fields),
                    "rule": rule_id,
                    "note": _RESTORED_AS_STORED if restoring else _KEPT_AS_STORED,
                }
            )
            continue
        errors.append(
            f"{resource_type} {', '.join(fields)} is outside Engineering's "
            f"rule {rule_id} for new values: "
            f"{STORAGE_HELPER_STRICTER_RULES[rule_id]['effect']}; accepted: "
            f"{_stricter_rule_accepts(rule_id, proposed)}"
        )
    if errors:
        return errors, kept, []
    warnings: list[dict[str, Any]] = []
    for rule_id, fields in _rule_instances(
        STORAGE_HELPER_PLAN_WARNINGS, resource_type, proposed
    ):
        text = _plan_warning_text(resource_type, rule_id, fields, proposed)
        if text is None or (
            stored is not None
            and _rule_carried(resource_type, rule_id, fields, proposed, stored)
        ):
            continue
        warnings.append(
            {"fields": list(fields), "rule": rule_id, "warning": text}
        )
    return errors, kept, warnings


# Release 2.12.0 Q1 (Josh, "4. Warnings yes"): the name and icon warnings
# above apply to these two types too, on create and update.
NAME_ICON_WARNING_HELPER_TYPES = frozenset({"input_boolean", "input_number"})
_NAME_ICON_WARNING_RULES = ("name_not_blank", "name_max_length", "icon_max_length")


def helper_name_icon_warnings(
    resource_type: str,
    proposed: dict[str, Any],
    stored: dict[str, Any] | None,
) -> list[str]:
    """Warn of a blank or over-long name or icon Core accepts (Q1).

    For a proposal ``validate_resource`` accepted.  ``stored`` is the item
    the plan read, or ``None`` for a create; a value carried from it
    unchanged gives no warning.
    """

    if resource_type not in NAME_ICON_WARNING_HELPER_TYPES:
        raise ValueError("resource_type has no name and icon warnings")
    warnings: list[str] = []
    for rule_id in _NAME_ICON_WARNING_RULES:
        fields = STORAGE_HELPER_PLAN_WARNINGS[rule_id]["fields"]
        if fields[0] not in proposed:
            continue
        text = _plan_warning_text(resource_type, rule_id, fields, proposed)
        if text is None or (
            stored is not None and _field_carried(fields[0], proposed, stored)
        ):
            continue
        warnings.append(text)
    return warnings


def _stricter_rule_accepts(rule_id: str, proposed: dict[str, Any]) -> str:
    """Say what a rule accepts, for this proposal's own settings where known.

    The text is built from the rule and the proposal's flags alone, so it
    never quotes a proposed or stored value.
    """

    if rule_id == "input_datetime_initial_readable":
        parts, form, example, also = _INPUT_DATETIME_INITIAL_FORMS[
            (proposed["has_date"], proposed["has_time"])
        ]
        return (
            f"initial as {form} for this helper ({parts}), for example "
            f'"{example}", also with {also}; omit initial to clear it'
        )
    return STORAGE_HELPER_STRICTER_RULES[rule_id]["accepts"]


def _rule_instances(
    table: dict[str, dict[str, Any]],
    resource_type: str,
    proposed: dict[str, Any],
) -> list[tuple[str, tuple[str, ...]]]:
    """List each rule check for a proposal, with the fields that check reads.

    A rule that judges fields one at a time is listed once per stated field,
    so one carried field never waives the rule for another.
    """

    instances: list[tuple[str, tuple[str, ...]]] = []
    for rule_id, rule in table.items():
        if resource_type not in rule["types"]:
            continue
        fields = rule["fields"]
        if rule_id in _PER_FIELD_RULES:
            instances.extend((rule_id, (field,)) for field in fields)
        elif len(fields) > 1 or fields[0] in proposed:
            instances.append((rule_id, fields))
    return instances


def _rule_carried(
    resource_type: str,
    rule_id: str,
    fields: tuple[str, ...],
    proposed: dict[str, Any],
    stored: dict[str, Any],
) -> bool:
    """Return whether what a rule refuses or warns of is what is stored."""

    # The two option rules are judged per option, so a stored option may
    # stay while other options are added, removed or reordered.
    options = stored.get("options")
    stored_options = options if isinstance(options, list) else []
    if rule_id == "input_select_option_not_empty":
        return any(
            type(option) is str and not option for option in stored_options
        )
    if rule_id == "input_select_option_max_length":
        return all(
            option in stored_options
            for option in proposed["options"]
            if len(option) > _INPUT_SELECT_OPTION_MAX_LENGTH
        )
    defaults = _STORAGE_HELPER_CORE_DEFAULTS[resource_type]
    return all(
        _field_carried(field, proposed, stored)
        # Core fills its default for a defaulted field the stored item
        # lacks on any update, so stating that default changes nothing.
        or (
            field not in stored
            and field in defaults
            and field in proposed
            and _same_json_value(proposed[field], defaults[field])
        )
        for field in fields
    )


def _stricter_rule_holds(
    rule_id: str,
    fields: tuple[str, ...],
    proposed: dict[str, Any],
) -> bool:
    """Return whether a Core-valid proposal meets one stricter rule."""

    value = proposed.get(fields[0])
    if rule_id == "timer_duration_max_hours":
        return _timer_duration_hours(value) <= _TIMER_START_MAX_HOURS
    if rule_id == "input_select_option_max_length":
        return all(
            len(option) <= _INPUT_SELECT_OPTION_MAX_LENGTH for option in value
        )
    if rule_id == "input_text_pattern_compiles":
        # A longer pattern is never compiled: input_text_pattern_max_length
        # refuses it, and compiling costs time in proportion to its length.
        return len(
            value
        ) > _INPUT_TEXT_PATTERN_MAX_LENGTH or _pattern_compiles(value)
    if rule_id == "input_text_pattern_max_length":
        return len(value) <= _INPUT_TEXT_PATTERN_MAX_LENGTH
    if rule_id == "input_datetime_initial_readable":
        initial = proposed.get("initial")
        # Core reads an absent or empty initial as no initial.
        return not initial or (
            _input_datetime_reading(
                proposed["has_date"], proposed["has_time"], initial
            )
            is not None
        )
    if rule_id == "counter_step_positive":
        return value >= 1
    if rule_id == "counter_minimum_not_above_maximum":
        minimum = proposed["minimum"]
        maximum = proposed["maximum"]
        return minimum is None or maximum is None or minimum <= maximum
    if rule_id == "counter_integer_64_bit":
        return value is None or (
            _COUNTER_STORE_MINIMUM <= value <= _COUNTER_STORE_MAXIMUM
        )
    raise ValueError("unknown stricter storage-helper rule")


def _plan_warning_text(
    resource_type: str,
    rule_id: str,
    fields: tuple[str, ...],
    proposed: dict[str, Any],
) -> str | None:
    """Return a plan warning's text when it applies to a proposal."""

    value = proposed.get(fields[0])
    if rule_id == "name_not_blank":
        applies = not value.strip()
    elif rule_id in {"name_max_length", "icon_max_length"}:
        applies = len(value) > _STORAGE_HELPER_TEXT_MAX_LENGTH
    elif rule_id == "timer_duration_years":
        hours = _timer_duration_hours(value)
        if hours <= _TIMER_LONG_WARNING_HOURS:
            return None
        return (
            f"timer duration is about {round(hours / _HOURS_PER_YEAR)} "
            "years: once started, the timer runs that long before it "
            "finishes."
        )
    elif rule_id == "input_select_option_not_empty":
        applies = "" in value
    elif rule_id == "input_datetime_initial_spelling":
        return _input_datetime_spelling_warning(proposed)
    elif rule_id == "counter_initial_within_bounds":
        initial = proposed["initial"]
        minimum = proposed["minimum"]
        maximum = proposed["maximum"]
        applies = (minimum is not None and initial < minimum) or (
            maximum is not None and initial > maximum
        )
    elif rule_id == "counter_integer_browser_exact":
        applies = value is not None and abs(value) > _COUNTER_BROWSER_EXACT
    else:
        raise ValueError("unknown storage-helper plan warning")
    if not applies:
        return None
    return STORAGE_HELPER_PLAN_WARNINGS[rule_id]["warning"].format(
        helper_type=resource_type, field=fields[0]
    )


def _input_datetime_spelling_warning(proposed: dict[str, Any]) -> str | None:
    """Say how Core reads an ``initial`` not spelled in its stored form."""

    if "initial" not in proposed:
        return None
    initial = proposed["initial"]
    if not initial:
        return (
            "input_datetime initial is empty: Home Assistant treats it as no "
            "initial value. Omit initial to clear it."
        )
    has_date = proposed["has_date"]
    has_time = proposed["has_time"]
    reading = _input_datetime_reading(has_date, has_time, initial)
    if reading is None:
        return None
    aware = False
    if isinstance(reading, datetime.datetime):
        text = reading.isoformat(sep=" ")
        aware = reading.tzinfo is not None
        # The stored form has neither a fraction of a second nor an offset.
        stored_form = reading.microsecond == 0 and not aware
    else:
        text = reading.isoformat()
        stored_form = True
    if stored_form and text == initial:
        return None
    form = _INPUT_DATETIME_INITIAL_FORMS[(has_date, has_time)][1]
    zone = " and converts it to its own time zone" if aware else ""
    return (
        f"input_datetime initial is not in the stored form {form}: Home "
        f"Assistant reads it as {text}{zone}."
    )


def _pattern_compiles(value: str) -> bool:
    try:
        with catch_warnings():
            # A pattern Python only warns about still compiles in Core.
            simplefilter("ignore")
            re.compile(value)
    except Exception:  # noqa: BLE001 - any failure is "does not compile"
        return False
    return True


def _input_datetime_reading(
    has_date: bool, has_time: bool, initial: str
) -> datetime.datetime | datetime.date | datetime.time | None:
    """Return what Core reads ``initial`` as, or ``None`` if unconfirmed."""

    try:
        if has_date and has_time:
            return _datetime_reading(initial)
        if has_date:
            return datetime.datetime.strptime(initial, _DATE_STR_FORMAT).date()
        return _time_reading(initial)
    except ValueError:
        # Core's regular-expression path raises for a matched but invalid
        # value, and the helper then fails to load.
        return None


def _time_reading(initial: str) -> datetime.time | None:
    """Reproduce Core's util/dt.py parse_time."""

    parts = initial.split(":")
    if len(parts) < 2:
        return None
    try:
        return datetime.time(
            int(parts[0]),
            int(parts[1]),
            int(parts[2]) if len(parts) > 2 else 0,
        )
    except (ValueError, OverflowError):
        return None


def _datetime_reading(initial: str) -> datetime.datetime | None:
    """Reproduce Core's util/dt.py regular-expression datetime reading."""

    match = _DATETIME_RE.match(initial)
    if match is None:
        return None
    parts = match.groupdict()
    if parts["microsecond"]:
        parts["microsecond"] = parts["microsecond"].ljust(6, "0")
    zone = parts.pop("tzinfo")
    tzinfo = None
    if zone == "Z":
        tzinfo = datetime.timezone.utc
    elif zone is not None:
        digits = zone[1:].replace(":", "")
        offset = datetime.timedelta(
            hours=int(digits[:2]),
            minutes=int(digits[2:4] or 0),
            seconds=int(digits[4:] or 0),
        )
        tzinfo = datetime.timezone(-offset if zone[0] == "-" else offset)
    return datetime.datetime(
        **{name: int(value) for name, value in parts.items() if value is not None},
        tzinfo=tzinfo,
    )


def keep_current_fields_refusal(
    resource_type: str,
    proposed_config: Any,
    keep_current_fields: Any,
) -> tuple[str, str] | None:
    """Judge a ``keep_current_fields`` request before any read (J-5).

    Returns ``None`` when the request is absent or well formed, otherwise a
    stable reason and a message that names no value.
    """

    if keep_current_fields is None:
        return None
    allowed = KEEP_CURRENT_FIELDS.get(resource_type)
    if (
        allowed is None
        or not isinstance(keep_current_fields, list)
        or not all(
            isinstance(field, str) and field in allowed
            for field in keep_current_fields
        )
        or len(set(keep_current_fields)) != len(keep_current_fields)
    ):
        return (
            "keep_current_fields_unsupported",
            "keep_current_fields is supported only for input_text, as a "
            "list naming initial once",
        )
    if isinstance(proposed_config, dict):
        for field in keep_current_fields:
            if field in proposed_config:
                return (
                    "keep_current_field_conflict",
                    f"{resource_type} {field} is named in "
                    "keep_current_fields and also set in proposed_config; "
                    "send one or the other",
                )
    return None


def apply_keep_current_fields(
    resource_type: str,
    proposed_config: dict[str, Any],
    current: Any,
    keep_current_fields: list[str] | None,
) -> tuple[dict[str, Any] | None, tuple[str, str] | None]:
    """Copy each kept field's exact stored value into the proposal (J-5).

    Call ``keep_current_fields_refusal`` first.  Returns the whole-item
    proposal to persist, or a stable reason and a message when the stored
    item lacks a field it was asked to keep.
    """

    merged = dict(proposed_config)
    for field in keep_current_fields or ():
        if not isinstance(current, dict) or field not in current:
            return None, (
                "keep_current_field_absent",
                f"{resource_type} {field} cannot be kept because the "
                "stored item has no such field; omit it from "
                "keep_current_fields to leave it unset",
            )
        merged[field] = _canonical(current[field])
    return merged, None


def _validate_required_name(
    config: dict[str, Any], resource_type: str
) -> list[str]:
    # Release 2.12.0 Q1: Core's own rule; a blank or over-long name is a
    # plan warning (``helper_name_icon_warnings``), not a refusal.
    value = config.get("name")
    if not isinstance(value, str) or not value:
        return [f"{resource_type} name must be a non-empty string"]
    return []


def _validate_helper_icon(
    config: dict[str, Any], resource_type: str
) -> list[str]:
    """Core's own icon rule for input_boolean and input_number (Q1).

    An over-long icon is a plan warning, not a refusal.  Scripts keep
    ``_validate_optional_icon``.
    """

    if "icon" not in config:
        return []
    value = config["icon"]
    if not isinstance(value, str) or ":" not in value:
        return [f"{resource_type} icon must be a prefix:name string"]
    return []


def _validate_optional_icon(
    config: dict[str, Any], resource_type: str
) -> list[str]:
    if "icon" not in config:
        return []
    value = config["icon"]
    if (
        not isinstance(value, str)
        or ":" not in value
        or len(value) > 255
    ):
        return [
            f"{resource_type} icon must be a bounded prefix:name string"
        ]
    return []


def _validate_optional_text(
    config: dict[str, Any],
    field: str,
    resource_type: str,
    maximum_length: int,
) -> list[str]:
    if field not in config:
        return []
    value = config[field]
    if not isinstance(value, str) or len(value) > maximum_length:
        return [f"{resource_type} {field} must be a bounded string"]
    return []


def _unknown_field_errors(
    config: dict[str, Any],
    allowed_fields: frozenset[str],
    resource_type: str,
) -> list[str]:
    unknown = sorted(
        str(field) for field in set(config) - allowed_fields
    )
    if not unknown:
        return []
    return [
        f"{resource_type} config contains unsupported fields: "
        + ", ".join(unknown)
    ]


MARKER_LIKE_TEXT_ERROR = (
    "text that looks like a redaction marker cannot be persisted in a change plan"
)


def persistence_safety_errors(
    value: Any,
    sensitive_values: tuple[str, ...] = (),
    *,
    segment_memo: SegmentMemo | None = None,
    stored_plan: bool = False,
    stored_record: bool = False,
) -> list[str]:
    """Detect secret material without returning or persisting a redacted copy.

    Configuration plans must retain exact operational input for hash binding and
    later application, so redaction is not a safe substitute here.  The shared
    recursive sanitizer is used only as a detector; any redaction or sanitation
    failure makes the value ineligible for plan persistence.  A caller-owned
    ``segment_memo`` only reuses identical segment scans within one job.

    Write-time request input is always checked in strict mode.  Only the
    re-scan of an already persisted plan passes ``stored_plan=True``: a
    persisted plan has lost the in-memory identity of Engineering's own
    markers, so it keeps the pre-HAMCP-191 marker tolerance (owner decision
    D11; removal tracked by HAMCP-207).

    HAMCP-779: ``stored_record=True`` is the strict mode with the verdict of
    the release before it, for a value a stored plan is judged by again
    (``sanitize_stored_record``). In strict mode, text that only looks like
    a redaction marker has its own message when it is the only find.
    """

    errors: list[str] = []
    if stored_plan:
        sanitized = rescan_stored_plan(
            value,
            known_secrets=sensitive_values,
            segment_memo=segment_memo,
        )
    elif stored_record:
        sanitized = sanitize_stored_record(
            value,
            known_secrets=sensitive_values,
            segment_memo=segment_memo,
        )
    else:
        sanitized = sanitize_untrusted_data(
            value,
            known_secrets=sensitive_values,
            segment_memo=segment_memo,
        )
    if sanitized.failed_closed or sanitized.redaction_applied:
        record_marker_collision_refusal(sanitized)
        marker_only = (
            not stored_plan
            and not stored_record
            and not sanitized.failed_closed
            and sanitized.redaction_categories == (MARKER_COLLISION_CATEGORY,)
        )
        errors.append(
            MARKER_LIKE_TEXT_ERROR
            if marker_only
            else "secret-bearing, webhook, or other prohibited sensitive data "
            "cannot be persisted in a change plan"
        )
    if any(
        isinstance(value, str)
        and (
            "/mcp/" in value.lower()
            or (
                "/mcp" in value.lower()
                and value.startswith(("http://", "https://"))
            )
        )
        for value in _values(value)
    ):
        errors.append(
            "authenticated MCP URLs cannot be persisted in a change plan"
        )
    return _deduplicate(errors)


def _mapping_keys_are_strings(value: Any) -> bool:
    if isinstance(value, dict):
        return all(
            isinstance(key, str) and _mapping_keys_are_strings(item)
            for key, item in value.items()
        )
    if isinstance(value, list):
        return all(_mapping_keys_are_strings(item) for item in value)
    return True


def _keys(value: Any):
    if isinstance(value, dict):
        for key, item in value.items():
            yield str(key)
            yield from _keys(item)
    elif isinstance(value, list):
        for item in value:
            yield from _keys(item)


def _values(value: Any):
    yield value
    if isinstance(value, dict):
        for item in value.values():
            yield from _values(item)
    elif isinstance(value, list):
        for item in value:
            yield from _values(item)


def _is_number(value: Any) -> bool:
    return (
        isinstance(value, (int, float))
        and not isinstance(value, bool)
        and math.isfinite(value)
    )


def _canonical(value: Any) -> Any:
    if isinstance(value, dict):
        return {
            str(key): _canonical(item)
            for key, item in sorted(
                value.items(), key=lambda pair: str(pair[0])
            )
        }
    if isinstance(value, list):
        return [_canonical(item) for item in value]
    return value


def _same_json_value(left: Any, right: Any) -> bool:
    """Compare two JSON values exactly: ``1``, ``1.0`` and ``true`` differ."""

    if type(left) is not type(right):
        return False
    if isinstance(left, dict):
        return left.keys() == right.keys() and all(
            _same_json_value(item, right[key]) for key, item in left.items()
        )
    if isinstance(left, list):
        return len(left) == len(right) and all(
            _same_json_value(item, other)
            for item, other in zip(left, right, strict=True)
        )
    return left == right


def _field_carried(
    field: str, proposed: dict[str, Any], stored: dict[str, Any]
) -> bool:
    """Return whether a field is absent from both or exactly the same."""

    if field not in proposed or field not in stored:
        return field not in proposed and field not in stored
    return _same_json_value(proposed[field], stored[field])


def _field_summary(
    resource_type: str, field: str, config: dict[str, Any]
) -> Any:
    if field in PRESENCE_AND_LENGTH_FIELDS.get(resource_type, ()):
        return presence_and_length(field, config)
    value = config.get(field)
    if (
        resource_type == "input_select"
        and field == "options"
        and isinstance(value, list)
    ):
        # Each option is shown, so a review sees what was added or removed.
        summary: dict[str, Any] = {
            "type": "list",
            "count": len(value),
            "items": [
                _summary(item) for item in value[:_OPTION_SUMMARY_LIMIT]
            ],
        }
        if len(value) > _OPTION_SUMMARY_LIMIT:
            summary["items_truncated"] = True
        return summary
    return _summary(value)


def presence_and_length(field: str, config: dict[str, Any]) -> dict[str, Any]:
    """Describe a field by presence and length only, never by value (J-5)."""

    if field not in config:
        return {"present": False, "length": None}
    value = config[field]
    return {
        "present": True,
        "length": len(value) if isinstance(value, str) else None,
    }


def _summary(value: Any) -> Any:
    if isinstance(value, list):
        return {"type": "list", "count": len(value)}
    if isinstance(value, dict):
        return {
            "type": "object",
            "keys": sorted(value)[:20],
            "key_count": len(value),
        }
    if isinstance(value, str):
        return value[:160] + ("..." if len(value) > 160 else "")
    return value


def _deduplicate(values: list[str]) -> list[str]:
    return list(dict.fromkeys(values))
