"""Core authority selection over the existing authenticated journal lifecycle."""

import re
from pathlib import Path

from ..ha_mcp_readmission.registry import RegistryBinding, SignedReleaseRegistry
from ..signed_registry.canonical import sha256_digest
from .models import (CAPABILITY_CHECKS_REASON, CORE_IDENTITY, CORE_PROTOCOL,
                     SIGNED_REFERENCE_STALE_REASON,
                     CoreAuthoritySelection, CoreAuthoritySource,
                     CoreAuthorityStatus)
from .profiles import (CORE_RUNTIME_CAPABILITY_PROFILES, SUPPORTED_CORE_RELEASES,
                       compiled_exact_authority)
from .probe_profiles import (CHILD_DEVICE_NAME_PARTS_PROBE_PROFILE,
                             compiled_probe_profile, known_probe_profile)
from .registry_models import CORE_REGISTRY_ID, CORE_REGISTRY_KEY_ID, CoreRegistryEnvelope


CORE_REGISTRY_URL = (
    "https://raw.githubusercontent.com/jeter-1/hass-mcp-admin/"
    "registry/upstream-trust/ha-core-release-registry.json"
)
CORE_REGISTRY_CACHE_PATH = Path("/data/ha-core-release-registry-cache.json")
CORE_REGISTRY_BINDING = RegistryBinding(
    registry_id=CORE_REGISTRY_ID,
    key_id=CORE_REGISTRY_KEY_ID,
    url=CORE_REGISTRY_URL,
    envelope_type=CoreRegistryEnvelope,
)

# Capability ids that must carry an exactly matching signed reference before
# they are selected: the mechanism for a future profile whose contract the
# runtime checks cannot verify by themselves. Empty today (HAMCP-156: every
# compiled runtime profile is verified by its own fresh observation). It is
# consulted only when no matching signed reference exists, never changes
# `auto_eligible`, and never overrides a denial.
CAPABILITY_CHECK_EXCLUSIONS: frozenset[str] = frozenset()
_RELEASE_VERSION = re.compile(r"[0-9]{4}\.[0-9]{1,2}\.[0-9]+")


def _default_probe_profile(version: str):
    """Strict profile for a Core with no compiled and no signed profile.

    Same release family as a compiled release uses that release's profile;
    otherwise the newest strict profile. A version that is not a plain
    YYYY.M.P release has no default, so nothing is collected for it.
    """
    if not _RELEASE_VERSION.fullmatch(version):
        return None
    family = version.rsplit(".", 1)[0]
    for release, _commit, _digest in SUPPORTED_CORE_RELEASES:
        if release.rsplit(".", 1)[0] == family:
            return compiled_probe_profile(release)
    return CHILD_DEVICE_NAME_PARTS_PROBE_PROFILE


class CoreReleaseRegistry(SignedReleaseRegistry):
    """Select only compiled Core contracts; independent keys, URL and cache."""

    def __init__(self, *, enabled: bool, public_key: str,
                 cache_path: Path = CORE_REGISTRY_CACHE_PATH,
                 fetcher=None, now=None):
        super().__init__(enabled=enabled, public_key=public_key,
                         cache_path=cache_path, fetcher=fetcher, now=now,
                         binding=CORE_REGISTRY_BINDING)

    def collection_token(self) -> str:
        """Fence a two-observation collection against registry/time movement."""
        authority = self.authority()
        return sha256_digest({
            "digest": authority.content_digest,
            "current": authority.positive_authority_current,
            "denied": authority.surface_denied,
            "revocations": [r.to_mapping() for r in authority.revocations],
        })

    def probe_profile_for(self, version: str):
        authority = self.authority()
        if authority.surface_denied or authority.revoked(CORE_IDENTITY, version):
            return None
        compiled = compiled_probe_profile(version)
        if compiled is not None:
            return compiled
        entry = authority.entry_for(CORE_IDENTITY, version)
        if entry is not None:
            return known_probe_profile(
                entry.probe_profile_id, entry.probe_profile_sha256)
        # No signed listing: only a fresh registry (which also carries every
        # denial and revocation) lets the code-owned default profile collect.
        return (_default_probe_profile(version)
                if authority.positive_authority_current else None)

    def selections(self, version: str) -> tuple[CoreAuthoritySelection, ...]:
        authority = self.authority()
        denied = authority.surface_denied or authority.revoked(CORE_IDENTITY, version)
        compiled = compiled_exact_authority(version)
        entry = authority.entry_for(CORE_IDENTITY, version)
        probe = self.probe_profile_for(version)
        references = {} if entry is None else {p.capability_id: p for p in entry.capabilities}
        result = list(compiled) if not denied else []
        compiled_ids = {capability for item in result for capability in item.capability_ids}
        for profile in CORE_RUNTIME_CAPABILITY_PROFILES:
            if profile.capability_id in compiled_ids:
                continue
            reference = references.get(profile.capability_id)
            exact = bool(
                reference is not None
                and reference.profile_id == profile.profile_id
                and reference.profile_version == profile.profile_version
                and reference.adapter_id == profile.adapter_id
                and reference.contract_fingerprint == profile.contract_fingerprint
            )
            basis = None
            if not denied:
                if probe is None or not profile.auto_eligible:
                    continue
                if not exact:
                    # Capability checks decide (HAMCP-156): an unlisted
                    # capability, a stale reference (`reference` present but
                    # not exact) or no entry. Fresh registry authority only.
                    if (not authority.positive_authority_current
                            or profile.capability_id in CAPABILITY_CHECK_EXCLUSIONS):
                        continue
                    basis = "stale" if reference is not None else "capability_checks"
            reason = ("verified_core_registry_denial" if denied
                      else SIGNED_REFERENCE_STALE_REASON if basis == "stale"
                      else CAPABILITY_CHECKS_REASON if basis == "capability_checks"
                      else "verified_core_compatible_release")
            material = {
                "model": "core-registry-selection-v1", "version": version,
                "profile": profile.to_mapping(), "denied": bool(denied),
                "entry": None if entry is None else entry.to_mapping(),
            }
            if basis is not None:
                material["basis"] = basis
            result.append(CoreAuthoritySelection(
                source=CoreAuthoritySource.VERIFIED_COMPATIBILITY,
                status=(CoreAuthorityStatus.DENY_ONLY if denied
                        else CoreAuthorityStatus.POSITIVE),
                profile_id=profile.profile_id,
                profile_version=profile.profile_version,
                adapter_id=profile.adapter_id,
                subject_identity=CORE_IDENTITY,
                subject_version=version,
                protocol=CORE_PROTOCOL,
                capability_ids=(profile.capability_id,),
                reason_code=reason,
                evidence_fingerprint=sha256_digest(material),
            ))
        return tuple(result)

    def selection_token(self, version: str) -> str:
        probe = self.probe_profile_for(version)
        return sha256_digest({
            "selections": [s.to_mapping() for s in self.selections(version)],
            "probe": None if probe is None else probe.contract_fingerprint,
        })
