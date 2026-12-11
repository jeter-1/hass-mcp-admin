"""Native dashboard setter admission and planning binding (HAMCP-641)."""

from __future__ import annotations

from typing import Any

from .atomicity import require_executable_atomicity
from .constants import (
    NATIVE_SETTER_COMMAND,
    PROTOCOL_VERSION,
    SHA256,
    UPSTREAM_CONFIG_HASH,
)
from .errors import AtomicityGateError, ProviderAdmissionError
from .json_codec import engineering_sha256
from .models import (
    AtomicityDecision,
    PatchCompilation,
    ProviderAdmission,
    ProviderPlanningProjection,
    ProviderResponseEvidence,
    ProviderRuntimeEvidence,
)


TOOL_NAME = NATIVE_SETTER_COMMAND
SETTER_PROFILE_ID = "core.dashboard_configuration_operation"
GETTER_PROFILE_ID = "core.dashboard_configuration_read"


def _compiled_fingerprint(capability_id: str) -> str:
    # Imported here: the profile table is large and only admission needs it.
    from ..ha_core_readmission.profiles import CORE_RUNTIME_CAPABILITY_PROFILES

    matches = [
        profile
        for profile in CORE_RUNTIME_CAPABILITY_PROFILES
        if profile.capability_id == capability_id
    ]
    if len(matches) != 1:
        raise ProviderAdmissionError("Compiled dashboard profile is unavailable")
    return matches[0].contract_fingerprint


def getter_contract_fingerprint() -> str:
    """The compiled native dashboard read profile's contract fingerprint."""

    return _compiled_fingerprint(GETTER_PROFILE_ID)


def getter_contract_hash() -> str:
    """The authority's sha256 of the compiled read profile's fingerprint."""

    return engineering_sha256({"getter": getter_contract_fingerprint()})


def native_runtime_evidence(core_release: str) -> ProviderRuntimeEvidence:
    """The setter evidence the native path admits for an observed Core release.

    The setter is Core's own ``lovelace/config/save``.  There is no per-release
    table: the compiled capability profile and its checks admit the release
    (ADR-025), so the evidence is the compiled contract plus the release seen.
    """

    if not isinstance(core_release, str) or not core_release:
        raise ProviderAdmissionError("Core release is unavailable")
    return ProviderRuntimeEvidence(
        upstream_version=core_release,
        protocol_version=PROTOCOL_VERSION,
        compatibility_entry=SETTER_PROFILE_ID,
        tool_name=TOOL_NAME,
        contract_fingerprint=_compiled_fingerprint(SETTER_PROFILE_ID),
        policy_classification="persistent_write",
    )


def _expected_contract() -> dict[str, str]:
    return {
        "protocol_version": PROTOCOL_VERSION,
        "compatibility_entry": SETTER_PROFILE_ID,
        "tool_name": TOOL_NAME,
        "contract_fingerprint": _compiled_fingerprint(SETTER_PROFILE_ID),
        "policy_classification": "persistent_write",
    }


def provider_contract_hash() -> str:
    """Release-independent hash of the admitted setter contract."""

    return engineering_sha256(
        {**_expected_contract(), "getter_contract_fingerprint": getter_contract_fingerprint()}
    )


# Names no caller may supply to the setter.  ``config`` is the one payload
# the setter carries (the governed approved configuration), so it is not
# prohibited here; everything else is outside the exact argument set.
POTENTIAL_EPHEMERAL_ARGUMENT_NAMES: tuple[str, ...] = ()
PROHIBITED_ARGUMENT_NAMES = (
    "python_transform",
    "title",
    "icon",
    "require_admin",
    "show_in_sidebar",
    "view_path",
    "return_screenshot",
    "resources",
    "preferences",
    "BestPracticeKey",
)


def admit_provider_contract(evidence: ProviderRuntimeEvidence) -> ProviderAdmission:
    if not isinstance(evidence.upstream_version, str) or not evidence.upstream_version:
        raise ProviderAdmissionError("Core release is unavailable")
    expected = _expected_contract()
    mismatches = tuple(
        field
        for field, expected_value in expected.items()
        if getattr(evidence, field) != expected_value
    )
    if mismatches:
        raise ProviderAdmissionError(
            "Exact dashboard setter contract mismatch: " + ",".join(mismatches)
        )
    return ProviderAdmission(
        admitted_for_planning=True,
        executable=True,
        exact_release=evidence.upstream_version,
        compatibility_entry=SETTER_PROFILE_ID,
        provider_contract_hash=provider_contract_hash(),
        diagnostic_codes=(
            "compiled_core_capability_contract_admitted",
            "operator_accepted_non_atomic_contract",
        ),
    )


def build_provider_projection(
    *,
    admission: ProviderAdmission,
    compilation: PatchCompilation,
    url_path: str,
    current_config_hash: str,
    atomicity: AtomicityDecision,
) -> ProviderPlanningProjection:
    if not admission.admitted_for_planning:
        raise ProviderAdmissionError("Provider contract was not admitted")
    if not UPSTREAM_CONFIG_HASH.fullmatch(current_config_hash):
        raise ProviderAdmissionError("Current config_hash is malformed")
    binding: dict[str, Any] = {
        "tool_name": TOOL_NAME,
        "target_url_path": url_path,
        "current_config_hash": current_config_hash,
        "resulting_configuration_sha256": compilation.resulting_sha256,
        "resulting_upstream_config_hash": compilation.resulting_upstream_config_hash,
        "resulting_size_bytes": compilation.resulting_size_bytes,
    }
    if not SHA256.fullmatch(compilation.resulting_sha256):
        raise ProviderAdmissionError("Resulting configuration hash is malformed")
    require_executable_atomicity(atomicity)
    executable = admission.executable
    blocked_reasons: list[str] = []
    return ProviderPlanningProjection(
        tool_name=TOOL_NAME,
        target_url_path=url_path,
        current_config_hash=current_config_hash,
        resulting_configuration_sha256=compilation.resulting_sha256,
        resulting_upstream_config_hash=compilation.resulting_upstream_config_hash,
        resulting_size_bytes=compilation.resulting_size_bytes,
        binding_sha256=engineering_sha256(binding),
        potential_ephemeral_argument_names=POTENTIAL_EPHEMERAL_ARGUMENT_NAMES,
        prohibited_argument_names=PROHIBITED_ARGUMENT_NAMES,
        executable=executable,
        blocked_reason=";".join(blocked_reasons),
    )


def require_executable_projection(projection: ProviderPlanningProjection) -> None:
    """Require the exact reviewed provider and explicit concurrency policy."""

    if not projection.executable:
        raise AtomicityGateError("Dashboard provider projection is not executable")


def project_provider_response(
    payload: Any,
    *,
    expected_url_path: str,
) -> ProviderResponseEvidence:
    """Retain the one reviewed native reply: ``None`` from the save command.

    Core's ``lovelace/config/save`` replies ``None``.  That reply claims nothing
    verifiable, so it is never proof: ``post_write_verified_claimed`` stays
    false and the exact read-back decides.
    """

    del expected_url_path
    if payload is not None:
        raise ProviderAdmissionError("Unsupported dashboard setter response model")
    projection = {"command": TOOL_NAME, "reply": None}
    return ProviderResponseEvidence(
        response_received=True,
        success_claimed=True,
        write_committed_claimed=True,
        post_write_verified_claimed=False,
        upstream_config_hash=None,
        response_evidence_sha256=engineering_sha256(projection),
        diagnostic_codes=(
            "provider_response_is_not_verification",
            "none_reply_is_not_proof",
            "readback_required",
        ),
    )


def validate_fingerprint(value: str) -> None:
    if not isinstance(value, str) or not SHA256.fullmatch(value):
        raise ProviderAdmissionError("Provider fingerprint is malformed")
