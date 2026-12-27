"""Match a signed ha-mcp release entry against the compiled 9.2.0 profile.

Used only by ``prepare_ha_mcp_release_registry_update.py``. The code was in the
runtime's ha-mcp readmission package and is unchanged; the runtime no longer
reads ha-mcp (HAMCP-652). Both scripts go with the ha-mcp release registry
(HAMCP-899).
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from pathlib import Path
import sys
from typing import Any, Sequence

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "hass_mcp_engineering_beta"))

from ha_mcp_engineering.ha_mcp_readmission.models import (  # noqa: E402
    CapabilityContract,
    CapabilityKind,
    CapabilityProfile,
    UpstreamSurface,
    evidence_fingerprint,
)
from ha_mcp_engineering.providers import upstream_reads_9_2 as _search_9_2  # noqa: E402
from ha_mcp_engineering.providers.upstream_search_8_6 import search_capability_contract  # noqa: E402
from ha_mcp_engineering.signed_registry import ReviewedReleaseEntry  # noqa: E402
from ha_mcp_engineering.upstream_tool_policy import (  # noqa: E402
    ReviewedReleaseToolContract,
    ReviewedUpstreamRelease,
    schema_fingerprint,
)


PROFILE_VERSION = 1
PROFILE_ID_PREFIX = "ha_mcp_binary_read_profile_"
ADAPTER_ID_PREFIX = "ha_mcp_read_gateway_adapter_"
CONTRACT_MODEL = "ha-mcp-binary-capability-contract-v1"


@dataclass(frozen=True)
class _BinaryErrorProbeContract:
    """One immutable error-envelope contract owned by this binary."""

    probe_id: str
    capability_id: str
    structured_code: str
    shape_fingerprint: str


@dataclass(frozen=True)
class _BinaryErrorContractAdapter:
    """A reviewed aggregate error contract with capability-local bindings."""

    adapter_id: str
    aggregate_fingerprint: str
    probes: tuple[_BinaryErrorProbeContract, ...]
    # None: legacy aggregate-selected adapter. A set: selected only for these
    # exact upstream versions, which no unversioned adapter may then serve.
    upstream_versions: frozenset[str] | None = None
    # None: captured from the exact shipped image. "source_derived": derived
    # from the exact pinned upstream source and proven only when the exact-image
    # lane executes its probes (HAMCP-319 design rule 9).
    evidence_class: str | None = None

    @property
    def probes_by_capability(
        self,
    ) -> dict[str, tuple[_BinaryErrorProbeContract, ...]]:
        values: dict[str, list[_BinaryErrorProbeContract]] = {}
        for probe in self.probes:
            values.setdefault(probe.capability_id, []).append(probe)
        return {
            capability_id: tuple(sorted(items, key=lambda item: item.probe_id))
            for capability_id, items in values.items()
        }


_LEGACY_ERROR_PROBES = (
    _BinaryErrorProbeContract(
        probe_id="invalid_search",
        capability_id="ha_search",
        structured_code="VALIDATION_FAILED",
        shape_fingerprint=(
            "63e37a2f037ff46e9908c41745aca0e368c0cb6811a28104c990113055abdfee"
        ),
    ),
    _BinaryErrorProbeContract(
        probe_id="missing_automation",
        capability_id="ha_config_get_automation",
        structured_code="RESOURCE_NOT_FOUND",
        shape_fingerprint=(
            "965faf0ef1864aad32d79da308763a92f024cf2d70cde40344832e76dbe85ba5"
        ),
    ),
    _BinaryErrorProbeContract(
        probe_id="missing_registry_entity",
        capability_id="ha_get_entity",
        structured_code="SERVICE_CALL_FAILED",
        shape_fingerprint=(
            "3e1148ad27428880af39facca3605d530996850931d3e55c5d908f69ecc2d9c8"
        ),
    ),
    _BinaryErrorProbeContract(
        probe_id="missing_state",
        capability_id="ha_get_state",
        structured_code="ENTITY_NOT_FOUND",
        shape_fingerprint=(
            "8a705d923e27b7f0bd5675c49b972697874db226303b0ad8e159b83793f1950c"
        ),
    ),
)
_ERROR_ADAPTERS = (
    # HAMCP-319 design rule 9: the exact 9.1.0 adapter is version-bound and
    # source-derived from the exact 9.1 call paths, then proven by the exact
    # OCI probes (amd64 standalone and app, synthetic loopback HA). Its
    # aggregate happens to equal 8.5's, but it is never selected by analogy:
    # an unversioned adapter is never attached to a version-bound release.
    _BinaryErrorContractAdapter(
        adapter_id="ha_mcp_error_contract_9_1_0_v1",
        aggregate_fingerprint="4ed5b1b4c0aaad0036b4625206e96739b40fc83ec1c944754fef1ed667a10437",
        probes=(
            _BinaryErrorProbeContract('invalid_search', 'ha_search', 'VALIDATION_FAILED', 'fc0f1e8bf02be61d2056f1c6f11fb7b861a74ecd98978a5a38076617ac5bf939'),
            _BinaryErrorProbeContract('missing_state', 'ha_get_state', 'ENTITY_NOT_FOUND', '8a705d923e27b7f0bd5675c49b972697874db226303b0ad8e159b83793f1950c'),
            _BinaryErrorProbeContract('missing_automation', 'ha_config_get_automation', 'RESOURCE_NOT_FOUND', '8053f5169c2558019d1a5adab930c1ed65855ff20cf3e677863ddfbe224c3aa3'),
            _BinaryErrorProbeContract('missing_registry_entity', 'ha_get_entity', 'SERVICE_CALL_FAILED', '3e1148ad27428880af39facca3605d530996850931d3e55c5d908f69ecc2d9c8'),
        ),
        upstream_versions=frozenset({"9.1.0"}),
        evidence_class="source_derived",
    ),
    # HAMCP-351: exact 9.1.2 is bound by its own adapter, never by analogy to
    # 9.1.0. Source review of bab615df found no change to these four call
    # paths, and the exact 9.1.2 OCI image reproduced every probe shape and the
    # aggregate against the same synthetic loopback HA as the 9.1.0 probes.
    _BinaryErrorContractAdapter(
        adapter_id="ha_mcp_error_contract_9_1_2_v1",
        aggregate_fingerprint="4ed5b1b4c0aaad0036b4625206e96739b40fc83ec1c944754fef1ed667a10437",
        probes=(
            _BinaryErrorProbeContract('invalid_search', 'ha_search', 'VALIDATION_FAILED', 'fc0f1e8bf02be61d2056f1c6f11fb7b861a74ecd98978a5a38076617ac5bf939'),
            _BinaryErrorProbeContract('missing_state', 'ha_get_state', 'ENTITY_NOT_FOUND', '8a705d923e27b7f0bd5675c49b972697874db226303b0ad8e159b83793f1950c'),
            _BinaryErrorProbeContract('missing_automation', 'ha_config_get_automation', 'RESOURCE_NOT_FOUND', '8053f5169c2558019d1a5adab930c1ed65855ff20cf3e677863ddfbe224c3aa3'),
            _BinaryErrorProbeContract('missing_registry_entity', 'ha_get_entity', 'SERVICE_CALL_FAILED', '3e1148ad27428880af39facca3605d530996850931d3e55c5d908f69ecc2d9c8'),
        ),
        upstream_versions=frozenset({"9.1.2"}),
        evidence_class="source_derived",
    ),
    # HAMCP-371 N31: exact 9.2.0 is bound by its own adapter, never by analogy
    # to 9.1.2. The four exact review probes ran against a real disposable
    # Core before seeding (docs/evidence/hamcp371/s8/probes-1) and every shape
    # and the aggregate equal the bound 9.1.2 record.
    _BinaryErrorContractAdapter(
        adapter_id="ha_mcp_error_contract_9_2_0_v1",
        aggregate_fingerprint="4ed5b1b4c0aaad0036b4625206e96739b40fc83ec1c944754fef1ed667a10437",
        probes=(
            _BinaryErrorProbeContract('invalid_search', 'ha_search', 'VALIDATION_FAILED', 'fc0f1e8bf02be61d2056f1c6f11fb7b861a74ecd98978a5a38076617ac5bf939'),
            _BinaryErrorProbeContract('missing_state', 'ha_get_state', 'ENTITY_NOT_FOUND', '8a705d923e27b7f0bd5675c49b972697874db226303b0ad8e159b83793f1950c'),
            _BinaryErrorProbeContract('missing_automation', 'ha_config_get_automation', 'RESOURCE_NOT_FOUND', '8053f5169c2558019d1a5adab930c1ed65855ff20cf3e677863ddfbe224c3aa3'),
            _BinaryErrorProbeContract('missing_registry_entity', 'ha_get_entity', 'SERVICE_CALL_FAILED', '3e1148ad27428880af39facca3605d530996850931d3e55c5d908f69ecc2d9c8'),
        ),
        upstream_versions=frozenset({"9.2.0"}),
        evidence_class="real_core_capture",
    ),
    _BinaryErrorContractAdapter(
        adapter_id="ha_mcp_error_contract_8_5_0_v1",
        aggregate_fingerprint="4ed5b1b4c0aaad0036b4625206e96739b40fc83ec1c944754fef1ed667a10437",
        probes=(
            _BinaryErrorProbeContract('invalid_search', 'ha_search', 'VALIDATION_FAILED', 'fc0f1e8bf02be61d2056f1c6f11fb7b861a74ecd98978a5a38076617ac5bf939'),
            _BinaryErrorProbeContract('missing_state', 'ha_get_state', 'ENTITY_NOT_FOUND', '8a705d923e27b7f0bd5675c49b972697874db226303b0ad8e159b83793f1950c'),
            _BinaryErrorProbeContract('missing_automation', 'ha_config_get_automation', 'RESOURCE_NOT_FOUND', '8053f5169c2558019d1a5adab930c1ed65855ff20cf3e677863ddfbe224c3aa3'),
            _BinaryErrorProbeContract('missing_registry_entity', 'ha_get_entity', 'SERVICE_CALL_FAILED', '3e1148ad27428880af39facca3605d530996850931d3e55c5d908f69ecc2d9c8'),
        ),
    ),

    _BinaryErrorContractAdapter(
        adapter_id="ha_mcp_error_contract_7_14_1_through_8_2_0_v1",
        aggregate_fingerprint=(
            "b1134b2e121e7f1827970ef5c7bac7f9437272e1c0a030d458167f9c2b2d0a9b"
        ),
        probes=_LEGACY_ERROR_PROBES,
    ),
    _BinaryErrorContractAdapter(
        adapter_id="ha_mcp_error_contract_8_4_1_v1",
        # Exact 8.6 OCI probes reproduce this aggregate (including the original
        # missing-automation shape). Reuse its binary behavior and stable ID;
        # the differing 8.5 shape remains separately bound above.
        aggregate_fingerprint=(
            "03000635a7b0a506c12a6f99ce86433a09683693a0e61d4265b1f11ec52b2d46"
        ),
        probes=tuple(
            replace(
                probe,
                shape_fingerprint=(
                    "fc0f1e8bf02be61d2056f1c6f11fb7b861a74ecd98978a5a38076617ac5bf939"
                ),
            )
            if probe.probe_id == "invalid_search"
            else probe
            for probe in _LEGACY_ERROR_PROBES
        ),
    ),
)
_ERROR_PROBE_CAPABILITIES = frozenset(
    probe.capability_id for probe in _LEGACY_ERROR_PROBES
)


def _profile_for_release(
    release: ReviewedUpstreamRelease,
) -> CapabilityProfile:
    policy = release.policy
    contracts = release.tool_contracts_by_name
    capabilities = tuple(
        CapabilityContract(
            capability_id=entry.upstream_name,
            kind=CapabilityKind.ORDINARY_READ,
            contract_fingerprint=search_capability_contract(release, entry)
            or _search_9_2.search_capability_contract(release, entry)
            or _expected_contract_fingerprint(
                tool_name=entry.upstream_name,
                argument_restrictions=entry.argument_restrictions,
                release_contract=contracts[entry.upstream_name],
            ),
        )
        for entry in policy.tools
        if entry.is_read_route
    )
    digest_id = release.policy_sha256.removeprefix("sha256:")[:16]
    return CapabilityProfile(
        profile_id=f"{PROFILE_ID_PREFIX}{digest_id}",
        profile_version=PROFILE_VERSION,
        surface=UpstreamSurface.HA_MCP,
        adapter_id=f"{ADAPTER_ID_PREFIX}{digest_id}",
        expected_identity=release.server_name,
        supported_protocols=release.allowed_protocol_versions,
        capabilities=capabilities,
    )


def _expected_contract_fingerprint(
    *,
    tool_name: str,
    argument_restrictions: Sequence[str],
    release_contract: ReviewedReleaseToolContract,
) -> str:
    return evidence_fingerprint(
        {
            "model": CONTRACT_MODEL,
            "tool_name": tool_name,
            "classification": release_contract.policy_classification,
            "argument_restrictions": list(argument_restrictions),
            "input_schema_fingerprint": (
                release_contract.input_schema_fingerprint
            ),
            "description_fingerprint": (
                release_contract.description_fingerprint
            ),
            "annotation_fingerprint": (
                release_contract.annotation_fingerprint
            ),
            "output_contract_fingerprint": (
                release_contract.output_contract_fingerprint
            ),
            "runtime_contract_fingerprint": (
                release_contract.runtime_contract_fingerprint
            ),
        }
    )


def _signed_matching_capabilities(
    entry: ReviewedReleaseEntry,
    release: ReviewedUpstreamRelease,
    profile: CapabilityProfile,
) -> tuple[str, ...]:
    selected_error_adapter = _error_adapter(
        release.error_contract_fingerprint,
        upstream_version=release.version,
    )
    observed_error_adapter = _error_adapter(
        entry.error_contract_fingerprint,
        upstream_version=entry.version,
    )
    signed = {item.tool_name: item for item in entry.tool_contracts}
    compiled = release.tool_contracts_by_name
    policy = release.policy.by_name
    provider_constraints: dict[str, list[Any]] = {}
    for constraint in entry.provider_argument_constraints:
        provider_constraints.setdefault(constraint.tool_name, []).append(
            constraint
        )
    matched: list[str] = []
    for capability in profile.capabilities:
        name = capability.capability_id
        remote = signed.get(name)
        known = compiled.get(name)
        policy_entry = policy.get(name)
        if remote is None or known is None or policy_entry is None:
            continue
        if not _error_contract_matches_capability(
            capability_id=name,
            selected_adapter=selected_error_adapter,
            observed_adapter=observed_error_adapter,
            selected_entity_status=(
                release.entity_lookup_missing_resource_status
            ),
            observed_entity_status=(
                entry.entity_lookup_missing_resource_status
            ),
        ):
            continue
        declared_provider_constraints = provider_constraints.get(name, [])
        provider_constraints_match = not declared_provider_constraints or (
            len(declared_provider_constraints) == 1
            and declared_provider_constraints[0].provider_id
            == "upstream_read_gateway"
            and declared_provider_constraints[0].constraints_fingerprint
            == schema_fingerprint(
                {
                    "argument_restrictions": list(
                        policy_entry.argument_restrictions
                    )
                }
            )
        )
        if (
            remote.policy_classification == policy_entry.classification
            and policy_entry.is_read_route
            and remote.reviewed_automatic_read == known.reviewed_automatic_read
            and remote.quarantine_reason == known.quarantine_reason
            and remote.input_schema_fingerprint
            == known.input_schema_fingerprint
            and remote.description_fingerprint
            == known.description_fingerprint
            and remote.annotation_fingerprint
            == known.annotation_fingerprint
            and remote.output_contract_fingerprint
            == known.output_contract_fingerprint
            and remote.runtime_contract_fingerprint
            == known.runtime_contract_fingerprint
            and remote.argument_restrictions
            == policy_entry.argument_restrictions
            and provider_constraints_match
        ):
            matched.append(name)
    return tuple(sorted(matched))


_VERSION_BOUND_ERROR_ADAPTER_VERSIONS = frozenset(
    version
    for adapter in _ERROR_ADAPTERS
    if adapter.upstream_versions is not None
    for version in adapter.upstream_versions
)


def _error_adapter(
    aggregate_fingerprint: str,
    *,
    upstream_version: str,
) -> _BinaryErrorContractAdapter | None:
    """Select only a compiled error adapter; signed data supplies no logic.

    A version-bound adapter serves only its exact versions, and those
    versions are never served by an unversioned adapter with an equal
    aggregate (no attachment by analogy).
    """

    version_bound = upstream_version in _VERSION_BOUND_ERROR_ADAPTER_VERSIONS
    return next(
        (
            adapter
            for adapter in _ERROR_ADAPTERS
            if adapter.aggregate_fingerprint == aggregate_fingerprint
            and (
                upstream_version in adapter.upstream_versions
                if adapter.upstream_versions is not None
                else not version_bound
            )
        ),
        None,
    )


def _error_contract_matches_capability(
    *,
    capability_id: str,
    selected_adapter: _BinaryErrorContractAdapter | None,
    observed_adapter: _BinaryErrorContractAdapter | None,
    selected_entity_status: str,
    observed_entity_status: str,
) -> bool:
    """Compare only the binary-owned error probes bound to one capability."""

    if capability_id not in _ERROR_PROBE_CAPABILITIES:
        return True
    if selected_adapter is None or observed_adapter is None:
        return False
    selected = selected_adapter.probes_by_capability.get(capability_id, ())
    observed = observed_adapter.probes_by_capability.get(capability_id, ())
    if not selected or selected != observed:
        return False
    if capability_id == "ha_get_entity":
        return selected_entity_status == observed_entity_status
    return True
