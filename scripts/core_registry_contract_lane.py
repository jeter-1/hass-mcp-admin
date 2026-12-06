"""Disposable-lane authority only; never imported by the Engineering runtime.

An ephemeral key allows CI to exercise the actual signature verifier and Core
source probes. This is candidate contract evidence, not publication authority.
"""

import base64
from contextlib import contextmanager
import functools
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import sys
from unittest.mock import patch

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "scripts"), str(ROOT / "hass_mcp_engineering_beta")]
from core_lane_bindings import CHILD_DEVICE_NAME_PARTS, provenance_name, reviewed_lane_binding
from prepare_core_release_registry import prepare_candidate, sign_candidate
from ha_mcp_engineering.ha_core_readmission.registry import CoreReleaseRegistry
from ha_mcp_engineering.ha_core_readmission.probe_profiles import (
    CHILD_DEVICE_PROBE_PROFILE, CHILD_DEVICE_NAME_PARTS_PROBE_PROFILE,
)
from ha_mcp_engineering.ha_core_readmission import registry as registry_module
from ha_mcp_engineering.ha_core_readmission.models import CAPABILITY_CHECKS_REASON
from ha_mcp_engineering.ha_core_readmission.profiles import (
    CORE_CAPABILITY_PROFILES, CORE_RUNTIME_CAPABILITY_PROFILES, CORE_TYPED_OPERATION_PROFILES,
    compiled_exact_authority)
from ha_mcp_engineering.ha_core_readmission.runtime import CORE_RECOVERY_FLAP_CONFIRMATIONS
from ha_mcp_engineering.signed_registry import canonical_json


# Exact releases, digests and semantics come only from the one reviewed list in
# scripts/core_lane_bindings.py (HAMCP-159); there is no local version list.


def _lane_binding(core_version):
    binding = reviewed_lane_binding(core_version)
    if binding is None:
        raise ValueError("unknown disposable Core release")
    return binding


def probe_profile_for(core_version):
    """The reviewed device-registry probe profile for one exact disposable Core."""
    return (CHILD_DEVICE_NAME_PARTS_PROBE_PROFILE
            if _lane_binding(core_version).device_registry == CHILD_DEVICE_NAME_PARTS
            else CHILD_DEVICE_PROBE_PROFILE)


def lane_entry(version):
    """Closed disposable fixtures, never runtime admission or caller image input."""
    binding = _lane_binding(version)
    from core_release_evidence import context
    import copy
    supplied = context(version)
    entry = (copy.deepcopy(supplied["provenance"]) if supplied is not None else
             json.loads((ROOT / "tests/fixtures" / provenance_name(version)).read_text()))
    if entry["version"] != version:
        raise ValueError("disposable Core fixture version mismatch")
    if entry.get("image_index_digest") != binding.image_index_digest:
        raise ValueError("disposable Core fixture digest mismatch")
    return entry


async def reconcile_through_gate(runtime, trigger="periodic"):
    """Admit newly signed authority the way the supervisor does (HAMCP-215).

    A withheld or retired Core is published again only after consecutive
    complete background verifications; an on-demand trigger never admits. Each
    verification is a full probe of the disposable Core, bounded by the flap
    confirmation count, and nothing runs once the outcome is known.
    """
    snapshot = await runtime.reconcile_once(trigger)
    for _ in range(CORE_RECOVERY_FLAP_CONFIRMATIONS - 1):
        if snapshot["recovery"]["recovery_state"] != "confirming":
            break
        snapshot = await runtime.reconcile_once(trigger)
    return snapshot


UNLISTED_CORE_VERSION = "2099.1.0"
_REFERENCE_FIELDS = ("capability_id", "profile_id", "profile_version", "adapter_id", "contract_fingerprint")


def _signed_journal(entry, profiles, probe):
    """One ephemeral-key journal listing ``profiles`` for ``entry``'s version."""
    evidence = b"Disposable test authority only; actual contract result follows."
    entry = dict(entry)
    entry.update({
        "evidence_sha256": hashlib.sha256(evidence).hexdigest(),
        "probe_profile_id": probe.profile_id,
        "probe_profile_sha256": probe.contract_fingerprint,
        "capabilities": [{name: profile.to_mapping()[name] for name in _REFERENCE_FIELDS}
                         for profile in profiles],
    })
    key = Ed25519PrivateKey.generate()
    now = datetime.now(timezone.utc)
    candidate = canonical_json(prepare_candidate(
        entry=entry, evidence=evidence, previous=None,
        public_key=key.public_key(), now=now,
    ))
    signed = sign_candidate(candidate, expected_sha256=hashlib.sha256(candidate).hexdigest(),
                            previous=None, key=key, now=now)
    return key, signed


def _registry(key, cache_path, journal):
    """A registry whose transport fails until ``journal["payload"]`` is set."""
    async def fetch(_url, _maximum):
        if journal.get("payload") is None:
            raise OSError("No disposable test authority yet")
        return journal["payload"]

    return CoreReleaseRegistry(
        enabled=True, public_key=base64.b64encode(key.public_key().public_bytes_raw()).decode(),
        fetcher=fetch, cache_path=cache_path,
    )


def _admitted(health):
    return {p["capability_id"] for p in health["authority_profiles"]
            if p["disposition"].startswith("admitted_")}


def _assert_basis(health, listed_ids):
    """Each admitted capability discloses its basis in health, per capability."""
    for decision in health["authority_profiles"]:
        if not decision["disposition"].startswith("admitted_"):
            continue
        assert decision["authority_source"] == "verified_compatibility"
        assert decision["reason_code"] == (
            "verified_compatible_contract_matched" if decision["capability_id"] in listed_ids
            else CAPABILITY_CHECKS_REASON), decision


@contextmanager
def signed_reference_regime():
    """Pin a signed-batch lane to the signed-reference path (HAMCP-156).

    The signed-batch lanes assert the exact references a signing batch lists,
    including capabilities it leaves dormant and the step that extends it. A
    runtime that also admits on capability checks would admit all of them, so
    these lanes exclude every runtime capability from capability checks and keep
    proving that a signed reference is what selects. The default path (an
    unsigned Core admitted on capability checks) is proven by
    configure_with_test_authority.
    """
    every = frozenset(profile.capability_id for profile in CORE_RUNTIME_CAPABILITY_PROFILES)
    with patch.object(registry_module, "CAPABILITY_CHECK_EXCLUSIONS", every):
        yield


def signed_reference_lane(function):
    """Run an async lane pinned to the signed-reference path (see signed_reference_regime)."""
    @functools.wraps(function)
    async def pinned(*args, **kwargs):
        with signed_reference_regime():
            return await function(*args, **kwargs)
    pinned.signed_reference_lane = True
    return pinned


def expected_admission(listed_ids):
    """Exact admitted set: listed references plus the auto-eligible rest, minus exclusions."""
    listed = set(listed_ids)
    return {p.capability_id for p in CORE_RUNTIME_CAPABILITY_PROFILES
            if p.capability_id in listed
            or (p.auto_eligible and p.capability_id not in registry_module.CAPABILITY_CHECK_EXCLUSIONS)}


async def configure_with_test_authority(runtime, configured, *, cache_path, expected_image,
                                       core_version):
    """Same executable: absent authority withheld, then both admission rules proven.

    Stage 1 (new default, HAMCP-156): the Core's version is not in the signed
    journal, so the fresh registry's capability checks admit every auto-eligible
    capability, and a capability excluded from them is refused. Stage 2 (signed
    step, unchanged): the journal lists the lane's references for the version,
    which are admitted on their exact reference while the rest stay on the
    capability checks. The runtime is left in the stage 2 state.
    """
    entry = lane_entry(core_version)
    assert expected_image == (
        "ghcr.io/home-assistant/home-assistant:" + entry["version"] + "@" + entry["image_index_digest"]
    )
    assert compiled_exact_authority(entry["version"]) == ()
    typed = _lane_binding(core_version).typed_operations
    profiles = CORE_CAPABILITY_PROFILES + (CORE_TYPED_OPERATION_PROFILES if typed else ())
    probe = probe_profile_for(core_version)
    listed_ids = {profile.capability_id for profile in profiles}

    # Stage 1: a signed entry for some other version leaves this Core unlisted.
    other = dict(entry, version=UNLISTED_CORE_VERSION,
                 entry_id="disposable-core-" + UNLISTED_CORE_VERSION + "-unlisted")
    excluded = next(p.capability_id for p in CORE_RUNTIME_CAPABILITY_PROFILES
                    if p.auto_eligible and p.capability_id not in listed_ids
                    and p.capability_id not in registry_module.CAPABILITY_CHECK_EXCLUSIONS)
    key, other_signed = _signed_journal(other, profiles[:1], probe)
    other_journal = {}
    other_registry = _registry(key, cache_path.with_name(cache_path.stem + "-unlisted" + cache_path.suffix),
                               other_journal)
    runtime.configure(configured, release_registry=other_registry)
    await runtime.reconcile_once("startup")
    before_unlisted = runtime.health_snapshot()
    assert before_unlisted["compatible_count"] == 0
    assert runtime.current_observation.version == entry["version"]
    other_journal["payload"] = other_signed
    assert await other_registry.refresh()
    unlisted_expected = expected_admission(())
    with patch.object(registry_module, "CAPABILITY_CHECK_EXCLUSIONS",
                      frozenset(registry_module.CAPABILITY_CHECK_EXCLUSIONS | {excluded})):
        unlisted_expected -= {excluded}
        await reconcile_through_gate(runtime)
        unlisted = runtime.health_snapshot()
        assert _admitted(unlisted) == unlisted_expected
        assert excluded not in _admitted(unlisted)
    _assert_basis(unlisted, set())
    assert unlisted["compatible_count"] == len(unlisted_expected)
    assert unlisted["fallback_count"] == 0

    # Stage 2: the signed step. The same runtime now sees this Core listed.
    key, signed = _signed_journal(entry, profiles, probe)
    journal = {}
    registry = _registry(key, cache_path, journal)
    # Neither code nor compiled authority changes between these observations.
    runtime.configure(configured, release_registry=registry)
    await runtime.reconcile_once("startup")
    before = runtime.health_snapshot()
    assert before["compatible_count"] == 0
    assert runtime.current_observation.version == entry["version"]
    journal["payload"] = signed
    assert await registry.refresh()
    # The withheld Core is admitted only through the restoration gate.
    await reconcile_through_gate(runtime)
    after = runtime.health_snapshot()
    expected = expected_admission(listed_ids)
    assert _admitted(after) == expected
    assert after["compatible_count"] == len(expected)
    _assert_basis(after, listed_ids)
    assert after["fallback_count"] == 0
    print("Core data-only authority contract: " + json.dumps({
        "version": entry["version"], "before": 0, "after": len(expected),
        "signed_references": len(listed_ids), "capability_checks": len(expected - listed_ids),
        "unlisted_core_admitted": len(unlisted_expected), "excluded_capability_refused": 1,
        "same_runtime_instance": True, "compiled_exact_authority": False,
        "ephemeral_test_signature": True, "production_authority": False,
    }, sort_keys=True))
    return {"admitted": len(expected), "signed_references": len(listed_ids),
            "capability_checks": len(expected - listed_ids)}
