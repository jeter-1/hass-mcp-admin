"""HAMCP-603 PR1: Core capability admission without a per-version signed listing.

Synthetic data only (versions 2099.x.y, ephemeral signatures, no Home Assistant).
A Core version the signed journal does not list is selected on its fresh,
authenticated capability checks. A signed denial, a revocation, a stale
registry and a failing observation all still refuse. The ha-mcp operational
providers keep their own exact-version gates (see OperationalPinsUnaffectedTests). A signed reference that no longer matches the compiled
profile is STALE (the capability checks decide; health discloses the reason).
"""
from __future__ import annotations

from copy import deepcopy
from dataclasses import replace
import hashlib
import json
from pathlib import Path
import sys
import tempfile
from datetime import timedelta
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "hass_mcp_engineering_beta"), str(ROOT / "tests")]

from core_registry_fixtures import CoreSigner, core_entry, core_revocation, NOW
from support.core_gate import reconcile_through_gate
from test_core_2026_10_device_registry import probe_inputs, fixture
from ha_mcp_engineering.ha_core_readmission import registry as registry_module
from ha_mcp_engineering.ha_core_readmission.models import (
    CORE_IDENTITY, CoreAuthoritySource, CoreAuthorityStatus)
from ha_mcp_engineering.ha_core_readmission.probe_profiles import (
    CHILD_DEVICE_NAME_PARTS_PROBE_PROFILE as NAME_PARTS,
    CHILD_DEVICE_PROBE_PROFILE as CHILD_DEVICES, LEGACY_PROBE_PROFILE,
    compiled_probe_profile)
from ha_mcp_engineering.ha_core_readmission.profiles import (
    CORE_RUNTIME_CAPABILITY_PROFILES as RUNTIME_PROFILES)
from ha_mcp_engineering.ha_core_readmission.registry import (
    CORE_REGISTRY_URL, CoreReleaseRegistry)
from ha_mcp_engineering.ha_core_readmission.registry_models import CoreRegistryEnvelope
from ha_mcp_engineering.ha_core_readmission.routes import (
    DEVICE_DEPENDENT_DELEGATED_TOOLS, RETIRED_DELEGATED_READS, delegated_provider_compatibility,
    delegated_requirements)
from ha_mcp_engineering.ha_core_readmission.runtime import CoreRuntime
from ha_mcp_engineering.ha_core_readmission.source import (
    capability_evidence_for_probes)

UNLISTED = "2099.1.0"
FIELDS = ("profile_id", "profile_version", "adapter_id", "contract_fingerprint")
# The six write profiles the architect named (D2 rows 3, 4, 8, 9, 10, 11).
WRITE_PROFILES = (
    "core.entity_registry_availability_operation",
    "core.entity_assistant_exposure_operation",
    "core.label_registry_operation",
    "core.dashboard_metadata_operation",
    "core.scene_configuration_operation",
    "core.scene_create_delete_operation",
)
DEVICE_TOOL = "ha_get_device"
DEVICE_CAPABILITY = "core.delegated_device_effective_area"
STALE = "signed_reference_stale"
MATCHED = "verified_compatible_contract_matched"
CHECKS = "verified_capability_checks"


def listed_entry(version, *, capabilities=None, **overrides):
    """A signed entry on the name-parts profile listing the given references."""
    entry = core_entry(version, typed_operations=True)
    entry.update(probe_profile_id=NAME_PARTS.profile_id,
                 probe_profile_sha256=NAME_PARTS.contract_fingerprint)
    entry["capabilities"] = [
        {k: p.to_mapping()[k] for k in ("capability_id", *FIELDS)}
        for p in (RUNTIME_PROFILES if capabilities is None else capabilities)]
    entry.update(overrides)
    return entry


class AdmissionBase(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.signer = CoreSigner()
        self.now = NOW
        self.raw = None
        self.records = None
        self.version = UNLISTED
        # HAMCP-711: /api/config components; None leaves the key out.
        self.components = ["diagnostics"]

        async def fetch(url, maximum):
            self.assertEqual(url, CORE_REGISTRY_URL)
            if self.raw is None:
                raise OSError("synthetic authority unavailable")
            return self.raw

        self.registry = CoreReleaseRegistry(
            enabled=True, public_key=self.signer.public_key_base64,
            cache_path=Path(self.tmp.name) / "core.json", fetcher=fetch,
            now=lambda: self.now)
        outer = self

        class Source:
            async def capture_core_snapshot(self):
                version = outer.version
                # HAMCP-711: with Core's diagnostics component loaded, as in production.
                inputs = probe_inputs(outer.registry.probe_profile_for(version),
                                      outer.records, version, diagnostics=True)
                if outer.components is None:
                    del inputs["rest_config"]["components"]
                else:
                    inputs["rest_config"]["components"] = outer.components
                evidence = capability_evidence_for_probes(**inputs)
                return {
                    "identity": CORE_IDENTITY, "connected": True,
                    "authenticated": True, "session_id": "synthetic-pr1",
                    "rest_config": {"version": version},
                    "websocket_auth_ok": {"type": "auth_ok", "ha_version": version},
                    "websocket_get_config": {"version": version},
                    "capability_evidence": evidence}

        self.core = CoreRuntime()
        self.core.configure(object(), source=Source(), release_registry=self.registry)

    async def publish(self, entries=None, revocations=()):
        """Append one signed envelope to the journal and refresh."""
        entries = [core_entry("2026.9.2")] if entries is None else entries
        if self.raw is None:
            self.raw = self.signer.journal_raw(
                entries=entries, revocations=list(revocations), generated_at=NOW)
        else:
            old = json.loads(self.raw)
            tip = CoreRegistryEnvelope.from_mapping(old["envelopes"][-1])
            envelope = self.signer.raw(
                sequence=tip.sequence + 1, previous_registry_sha256=tip.content_digest,
                generated_at=NOW, entries=entries, revocations=list(revocations))
            self.raw = self.signer.journal_raw(envelopes=[*old["envelopes"], envelope])
        self.assertTrue(await self.registry.refresh())

    async def reconcile(self):
        return await reconcile_through_gate(self.core)

    def decisions(self):
        return {p["capability_id"]: p for p in
                self.core.health_snapshot()["authority_profiles"]}

    def admitted(self):
        return {c for c, p in self.decisions().items()
                if p["disposition"].startswith("admitted_")}

    def reasons(self, capabilities=None):
        return {c: p["reason_code"] for c, p in self.decisions().items()
                if capabilities is None or c in capabilities}

    def device_route(self, adapter="9.2.0"):
        return self.core.route_status(
            delegated_requirements(DEVICE_TOOL), delegated_tool=DEVICE_TOOL,
            delegated_adapter_version=adapter)


class UnlistedCoreAdmissionTests(AdmissionBase):
    async def test_every_runtime_profile_is_admitted_on_capability_checks(self):
        await self.publish()
        health = await self.reconcile()
        self.assertEqual(len(RUNTIME_PROFILES), 41)  # HAMCP-711: + integration diagnostics read
        self.assertEqual(self.admitted(), {p.capability_id for p in RUNTIME_PROFILES})
        for capability in WRITE_PROFILES:
            with self.subTest(capability=capability):
                self.assertIn(capability, self.admitted())
        self.assertEqual(health["fallback_count"], 0)
        # No signed reference: every capability discloses the capability-check basis.
        self.assertEqual(set(self.reasons().values()), {CHECKS})
        for decision in self.decisions().values():
            self.assertEqual(decision["authority_source"], "verified_compatibility")
        for selection in self.registry.selections(UNLISTED):
            self.assertIs(selection.status, CoreAuthorityStatus.POSITIVE)
            self.assertEqual(selection.reason_code, CHECKS)

    async def test_without_the_diagnostics_component_only_the_diagnostics_read_is_withheld(self):
        # HAMCP-711: the component gate refusing, through the real admission path.
        diagnostics = "core.integration_diagnostics_read"
        everything = {p.capability_id for p in RUNTIME_PROFILES}
        await self.publish()
        for components in (None, [], "diagnostics", ["diagnostics_x", "frontend"]):
            with self.subTest(components=components):
                self.components = components
                await self.reconcile()
                self.assertEqual(everything - self.admitted(), {diagnostics})
                self.assertEqual(self.reasons({diagnostics}),
                                 {diagnostics: "capability_evidence_missing"})
                self.assertIsNone(self.core.acquire((diagnostics,)))
        self.components = ["diagnostics"]
        await self.reconcile()
        self.assertEqual(self.admitted(), everything)
        self.assertEqual(self.reasons({diagnostics}), {diagnostics: CHECKS})
        authority = self.core.acquire((diagnostics,))
        self.assertIsNotNone(authority)
        self.core.release(authority)

    async def test_unlisted_core_uses_name_parts_profile_with_the_signed_fingerprint(self):
        await self.publish()
        self.assertIs(self.registry.probe_profile_for(UNLISTED), NAME_PARTS)
        self.assertEqual(NAME_PARTS.contract_fingerprint,
                         listed_entry("2026.11.3")["probe_profile_sha256"])

    async def test_default_profile_family_rule(self):
        await self.publish()
        self.assertIs(self.registry.probe_profile_for("2026.12.0"), NAME_PARTS)
        self.assertIs(self.registry.probe_profile_for("2026.9.99"), CHILD_DEVICES)
        self.assertIsNone(compiled_probe_profile("2026.9.99"))
        for version in ("", "2099", "2099.1", "2099.1.0b1", "x.y.z", "2099.1.0\n"):
            with self.subTest(version=version):
                self.assertIsNone(self.registry.probe_profile_for(version))
        # A signed entry that names an unknown profile still fails closed.
        await self.publish([listed_entry(UNLISTED, probe_profile_id="unreviewed")])
        self.assertIsNone(self.registry.probe_profile_for(UNLISTED))
        self.assertEqual(self.registry.selections(UNLISTED), ())

    async def test_a_listed_entry_still_wins_the_probe_profile(self):
        await self.publish([listed_entry(UNLISTED, probe_profile_id=CHILD_DEVICES.profile_id,
                                         probe_profile_sha256=CHILD_DEVICES.contract_fingerprint)])
        self.assertIs(self.registry.probe_profile_for(UNLISTED), CHILD_DEVICES)

    async def test_useful_success_device_reads_admitted_on_9_2_0_and_refused_without_strict_device_observation(self):
        await self.publish()
        await self.reconcile()
        route = self.device_route("9.2.0")
        self.assertTrue(route["available"], route)
        self.assertEqual(route["disposition"], "admitted")
        # HAMCP-652: ha_get_entity is retired, so it has no route to admit.
        for tool in sorted(DEVICE_DEPENDENT_DELEGATED_TOOLS - RETIRED_DELEGATED_READS):
            with self.subTest(tool=tool):
                self.assertTrue(self.core.route_status(
                    delegated_requirements(tool), delegated_tool=tool,
                    delegated_adapter_version="9.2.0")["available"])
        self.assertTrue(delegated_provider_compatibility(
            tool_name=DEVICE_TOOL, core_version=UNLISTED, adapter_version="9.2.0",
            probe_profile=self.registry.probe_profile_for(UNLISTED))[0])
        # An unreviewed ha-mcp adapter is still refused on the same Core.
        self.assertFalse(self.device_route("9.9.9")["available"])
        self.assertFalse(self.device_route(None)["available"])
        # Missing or non-strict device observation: the read is withheld.
        for records in ({"devices": None, "entities": fixture()["entities"]},
                        {"devices": "not-a-list", "entities": fixture()["entities"]}):
            with self.subTest(records=repr(records["devices"])):
                self.records = records
                await self.reconcile()
                self.assertNotIn(DEVICE_CAPABILITY, self.admitted())
                self.assertFalse(self.device_route("9.2.0")["available"])
        self.records = None
        await self.reconcile()

    async def test_a_failing_observation_withholds_only_that_profile(self):
        await self.publish()
        records = fixture()
        records["devices"] = None
        self.records = records
        await self.reconcile()
        admitted = self.admitted()
        self.assertIn("core.basic_rest_read", admitted)
        self.assertNotIn(DEVICE_CAPABILITY, admitted)
        self.assertNotIn("core.direct_device_registry_read", admitted)
        self.assertEqual(self.reasons({DEVICE_CAPABILITY})[DEVICE_CAPABILITY],
                         "capability_evidence_missing")

    async def test_wrong_wire_shape_for_the_default_profile_is_not_admitted(self):
        await self.publish()
        self.records = json.loads((ROOT / "tests/fixtures/ha_core_2026_9_device_registry.json").read_text())
        await self.reconcile()
        self.assertNotIn(DEVICE_CAPABILITY, self.admitted())
        self.assertFalse(self.device_route("9.2.0")["available"])

    async def test_family_default_for_2026_9_collects_child_devices_shape(self):
        self.version = "2026.9.99"
        await self.publish()
        self.records = json.loads((ROOT / "tests/fixtures/ha_core_2026_9_device_registry.json").read_text())
        await self.reconcile()
        self.assertIn(DEVICE_CAPABILITY, self.admitted())
        self.assertTrue(self.device_route("9.2.0")["available"])

    async def assert_denied(self):
        await self.reconcile()
        self.assertEqual(self.admitted(), set())
        self.assertIsNone(self.registry.probe_profile_for(UNLISTED))
        for selection in self.registry.selections(UNLISTED):
            self.assertIs(selection.status, CoreAuthorityStatus.DENY_ONLY)
            self.assertEqual(selection.reason_code, "verified_core_registry_denial")

    async def test_signed_denial_wins_over_a_matching_signed_reference(self):
        await self.publish([listed_entry(UNLISTED)])
        await self.reconcile()
        self.assertEqual(self.admitted(), {p.capability_id for p in RUNTIME_PROFILES})
        await self.publish([], revocations=[core_revocation(UNLISTED)])
        await self.assert_denied()

    async def test_signed_denial_without_any_reference_denies(self):
        await self.publish(revocations=[core_revocation(UNLISTED)])
        await self.assert_denied()

    async def test_revoked_core_never_admits_through_the_default_profile_and_state_stays_readable(self):
        await self.publish(revocations=[core_revocation(UNLISTED)])
        health = await self.reconcile()
        self.assertEqual(self.admitted(), set())
        self.assertIsNone(self.registry.probe_profile_for(UNLISTED))
        route = self.device_route("9.2.0")
        self.assertFalse(route["available"])
        self.assertEqual(route["disposition"], "quarantined")
        self.assertIn("ha_mcp_child_device_contract_unproven", route["reason_codes"])
        # The denied state stays readable to a client.
        self.assertEqual(self.decisions()[DEVICE_CAPABILITY]["disposition"], "held")
        self.assertEqual(self.reasons({DEVICE_CAPABILITY})[DEVICE_CAPABILITY],
                         "verified_core_registry_denial")
        self.assertEqual(health["fallback_count"], 0)
        self.assertEqual(self.core.acquire(("core.basic_rest_read",)), None)

    async def test_revocation_of_one_version_leaves_another_unlisted_version_admitted(self):
        await self.publish(revocations=[core_revocation("2099.1.1")])
        await self.reconcile()
        self.assertEqual(self.admitted(), {p.capability_id for p in RUNTIME_PROFILES})

    async def test_surface_denial_never_admits(self):
        await self.publish()
        with patch.object(self.registry, "_surface_denied", True):
            self.assertIsNone(self.registry.probe_profile_for(UNLISTED))
            for selection in self.registry.selections(UNLISTED):
                self.assertIs(selection.status, CoreAuthorityStatus.DENY_ONLY)

    async def test_no_fresh_registry_authority_means_no_capability_admission(self):
        # Never fetched.
        self.assertEqual(self.registry.selections(UNLISTED), ())
        await self.reconcile()
        self.assertEqual(self.admitted(), set())
        # Fresh, then expired.
        await self.publish()
        self.assertTrue(self.registry.selections(UNLISTED))
        self.now = NOW + timedelta(days=400)
        self.assertEqual(self.registry.selections(UNLISTED), ())
        await self.reconcile()
        self.assertEqual(self.admitted(), set())
        # Disabled registry is inert.
        disabled = CoreReleaseRegistry(enabled=False, public_key="unused",
                                       cache_path=Path(self.tmp.name) / "off.json")
        self.assertEqual(disabled.selections(UNLISTED), ())

    async def test_the_default_profile_and_a_compiled_release_need_a_fresh_registry(self):
        from ha_mcp_engineering.ha_core_readmission.profiles import SUPPORTED_CORE_RELEASES
        compiled = SUPPORTED_CORE_RELEASES[-1][0]

        def verified(version):
            return tuple(s for s in self.registry.selections(version)
                         if s.source is CoreAuthoritySource.VERIFIED_COMPATIBILITY)

        # Never fetched: no default profile collects, and a compiled release
        # gains no capability-check selection.
        self.assertIsNone(self.registry.probe_profile_for(UNLISTED))
        self.assertEqual(verified(compiled), ())
        await self.publish()
        self.assertIsNotNone(self.registry.probe_profile_for(UNLISTED))
        self.assertTrue(verified(compiled))
        # Expired: both close again (a denial would still be honoured).
        self.now = NOW + timedelta(days=400)
        self.assertIsNone(self.registry.probe_profile_for(UNLISTED))
        self.assertEqual(verified(compiled), ())

    async def test_a_failed_fetch_on_a_fresh_cache_still_admits_and_expiry_closes_it(self):
        # ADR-025: admission by capability needs current positive authority,
        # not a successful fetch each time.
        await self.publish()
        self.raw = None  # the next fetch raises OSError
        self.assertFalse(await self.registry.refresh())
        self.assertTrue(self.registry.selections(UNLISTED))
        await self.reconcile()
        self.assertEqual(self.admitted(), {p.capability_id for p in RUNTIME_PROFILES})
        self.now = NOW + timedelta(days=400)
        self.assertFalse(await self.registry.refresh())
        self.assertEqual(self.registry.selections(UNLISTED), ())

    async def test_expiry_closes_capability_checks_but_keeps_compiled_exact_authority(self):
        from ha_mcp_engineering.ha_core_readmission.profiles import SUPPORTED_CORE_RELEASES
        compiled = SUPPORTED_CORE_RELEASES[-1][0]
        await self.publish()
        self.now = NOW + timedelta(days=400)
        selections = self.registry.selections(compiled)
        self.assertTrue(selections)
        self.assertEqual({s.source for s in selections},
                         {CoreAuthoritySource.COMPILED_EXACT})
        self.assertEqual(self.registry.selections(UNLISTED), ())

    async def test_surface_denial_also_withholds_compiled_exact_authority(self):
        from ha_mcp_engineering.ha_core_readmission.profiles import SUPPORTED_CORE_RELEASES
        compiled = SUPPORTED_CORE_RELEASES[-1][0]
        await self.publish()
        self.assertIn(CoreAuthoritySource.COMPILED_EXACT,
                      {s.source for s in self.registry.selections(compiled)})
        with patch.object(self.registry, "_surface_denied", True):
            selections = self.registry.selections(compiled)
            self.assertTrue(selections)
            self.assertEqual({s.status for s in selections},
                             {CoreAuthorityStatus.DENY_ONLY})
            self.assertNotIn(CoreAuthoritySource.COMPILED_EXACT,
                             {s.source for s in selections})

    async def test_a_profile_that_is_not_auto_eligible_is_never_selected(self):
        target = "core.created_helper_delete_operation"
        profiles = tuple(replace(p, auto_eligible=False) if p.capability_id == target else p
                         for p in RUNTIME_PROFILES)
        with patch.object(registry_module, "CORE_RUNTIME_CAPABILITY_PROFILES", profiles):
            await self.publish()
            self.assertNotIn(target, {s.capability_ids[0] for s in self.registry.selections(UNLISTED)})
            self.assertEqual(len(self.registry.selections(UNLISTED)), len(RUNTIME_PROFILES) - 1)
            # An exact signed reference does not make it eligible either.
            await self.publish([listed_entry(UNLISTED)])
            self.assertNotIn(target, {s.capability_ids[0] for s in self.registry.selections(UNLISTED)})

    async def test_each_failed_capability_is_isolated_with_a_closed_reason(self):
        await self.publish()
        records = fixture()
        records["entities"] = None
        self.records = records
        await self.reconcile()
        self.assertNotIn("core.non_device_registry_read", self.admitted())
        self.assertIn("core.basic_rest_read", self.admitted())
        self.assertRegex(self.reasons({"core.non_device_registry_read"})["core.non_device_registry_read"],
                         r"^[a-z0-9_]+$")


class SignedListingTests(AdmissionBase):
    async def test_exact_signed_listing_keeps_the_signed_path_and_reason(self):
        self.version = "2099.2.0"
        await self.publish([listed_entry("2099.2.0")])
        await self.reconcile()
        self.assertEqual(self.admitted(), {p.capability_id for p in RUNTIME_PROFILES})
        self.assertEqual(set(self.reasons().values()), {MATCHED})
        for selection in self.registry.selections("2099.2.0"):
            self.assertEqual(selection.reason_code, "verified_core_compatible_release")

    async def test_unlisted_capabilities_fall_to_capability_checks_not_denial(self):
        listed = [p for p in RUNTIME_PROFILES if p.capability_id not in WRITE_PROFILES]
        await self.publish([listed_entry(UNLISTED, capabilities=listed)])
        await self.reconcile()
        self.assertEqual(self.admitted(), {p.capability_id for p in RUNTIME_PROFILES})
        omitted = [s for s in self.registry.selections(UNLISTED)
                   if s.capability_ids[0] in WRITE_PROFILES]
        self.assertEqual(len(omitted), len(WRITE_PROFILES))
        for selection in omitted:
            self.assertIs(selection.status, CoreAuthorityStatus.POSITIVE)
            self.assertEqual(selection.reason_code, CHECKS)
        # Per capability: the listed references keep the signed basis, the omitted
        # ones disclose the capability-check basis.
        for capability, reason in self.reasons().items():
            self.assertEqual(reason, CHECKS if capability in WRITE_PROFILES else MATCHED, capability)

    async def test_omitted_capability_still_needs_its_observation(self):
        listed = [p for p in RUNTIME_PROFILES if p.capability_id != DEVICE_CAPABILITY]
        await self.publish([listed_entry(UNLISTED, capabilities=listed)])
        self.records = {"devices": None, "entities": fixture()["entities"]}
        await self.reconcile()
        self.assertNotIn(DEVICE_CAPABILITY, self.admitted())

    async def test_stale_reference_is_treated_as_no_reference_for_each_identity_field(self):
        for field in FIELDS:
            with self.subTest(field=field):
                entry = listed_entry(UNLISTED)
                target = next(c for c in entry["capabilities"]
                              if c["capability_id"] == "core.label_registry_operation")
                value = target[field]
                target[field] = ("sha256:" + "0" * 64 if field == "contract_fingerprint"
                                 else value + 1 if field == "profile_version"
                                 else f"{value}_old")
                await self.publish([entry])
                health = await self.reconcile()
                self.assertEqual(health["fallback_count"], 0)
                self.assertEqual(self.admitted(), {p.capability_id for p in RUNTIME_PROFILES})
                reasons = self.reasons()
                self.assertEqual(reasons["core.label_registry_operation"], STALE)
                self.assertEqual({v for c, v in reasons.items()
                                  if c != "core.label_registry_operation"}, {MATCHED})
                selected = {s.capability_ids[0]: s for s in self.registry.selections(UNLISTED)}
                self.assertEqual(selected["core.label_registry_operation"].reason_code, STALE)
                self.assertIs(selected["core.label_registry_operation"].status,
                              CoreAuthorityStatus.POSITIVE)

    async def test_stale_reference_is_never_a_second_authority(self):
        # A stale reference admits only with its own passing observation.
        entry = listed_entry(UNLISTED)
        next(c for c in entry["capabilities"] if c["capability_id"] == DEVICE_CAPABILITY)[
            "contract_fingerprint"] = "sha256:" + "1" * 64
        await self.publish([entry])
        self.records = {"devices": None, "entities": fixture()["entities"]}
        await self.reconcile()
        self.assertNotIn(DEVICE_CAPABILITY, self.admitted())

    async def test_stale_reference_does_not_change_route_status_output(self):
        await self.publish([listed_entry(UNLISTED)])
        await self.reconcile()
        fresh = {tool: self.core.route_status(delegated_requirements(tool) or ("core.label_registry_operation",),
                                              delegated_tool=tool, delegated_adapter_version="9.2.0")
                 for tool in sorted(DEVICE_DEPENDENT_DELEGATED_TOOLS)}
        fresh["label"] = self.core.route_status(("core.label_registry_operation",))
        entry = listed_entry(UNLISTED)
        next(c for c in entry["capabilities"] if c["capability_id"] == "core.label_registry_operation")[
            "contract_fingerprint"] = "sha256:" + "2" * 64
        await self.publish([entry])
        await self.reconcile()
        self.assertEqual(self.reasons({"core.label_registry_operation"})["core.label_registry_operation"], STALE)
        stale = {tool: self.core.route_status(delegated_requirements(tool) or ("core.label_registry_operation",),
                                              delegated_tool=tool, delegated_adapter_version="9.2.0")
                 for tool in sorted(DEVICE_DEPENDENT_DELEGATED_TOOLS)}
        stale["label"] = self.core.route_status(("core.label_registry_operation",))
        for key in fresh:
            with self.subTest(route=key):
                self.assertEqual(stale[key]["available"], True)
                self.assertEqual({k: v for k, v in stale[key].items() if k != "generation"},
                                 {k: v for k, v in fresh[key].items() if k != "generation"})
        self.assertNotIn(STALE, json.dumps(stale["label"], default=str))

    async def test_stale_reference_does_not_beat_a_denial(self):
        entry = listed_entry(UNLISTED)
        entry["capabilities"][0]["contract_fingerprint"] = "sha256:" + "3" * 64
        await self.publish([entry])
        await self.publish([], revocations=[core_revocation(UNLISTED)])
        await self.reconcile()
        self.assertEqual(self.admitted(), set())
        for selection in self.registry.selections(UNLISTED):
            self.assertIs(selection.status, CoreAuthorityStatus.DENY_ONLY)
            self.assertEqual(selection.reason_code, "verified_core_registry_denial")

    async def test_stale_reference_with_unreviewed_probe_profile_is_not_admitted(self):
        entry = listed_entry(UNLISTED, probe_profile_sha256="sha256:" + "4" * 64)
        entry["capabilities"][0]["contract_fingerprint"] = "sha256:" + "3" * 64
        await self.publish([entry])
        await self.reconcile()
        self.assertEqual(self.admitted(), set())

    async def test_reference_change_retires_the_authority_generation(self):
        await self.publish([listed_entry(UNLISTED)])
        token = self.registry.selection_token(UNLISTED)
        entry = listed_entry(UNLISTED)
        entry["capabilities"][0]["contract_fingerprint"] = "sha256:" + "5" * 64
        await self.publish([entry])
        self.assertNotEqual(token, self.registry.selection_token(UNLISTED))


class UnverifiableProfileMechanismTests(AdmissionBase):
    """Q-A: a code-owned set for a future unverifiable profile; empty today."""

    def test_the_set_is_empty_today_and_every_profile_stays_auto_eligible(self):
        self.assertEqual(registry_module.CAPABILITY_CHECK_EXCLUSIONS, frozenset())
        self.assertTrue(all(p.auto_eligible for p in RUNTIME_PROFILES))
        self.assertTrue(next(p for p in RUNTIME_PROFILES
                             if p.capability_id == "core.created_helper_delete_operation").auto_eligible)

    def test_compiled_profiles_and_probe_fingerprints_are_unchanged(self):
        def digest_of(profiles):
            return hashlib.sha256(json.dumps(
                [p.to_mapping() for p in profiles], sort_keys=True).encode()).hexdigest()
        # HAMCP-641 added exactly one profile (R5 corrected its recovery text); the 39 earlier ones are byte-identical.
        added = "core.dashboard_configuration_operation"
        # HAMCP-711 added exactly one more (R713-02 added its admin check to
        # its contract); the 40 before it are byte-identical.
        diagnostics = "core.integration_diagnostics_read"
        self.assertEqual(
            digest_of([p for p in RUNTIME_PROFILES if p.capability_id not in {added, diagnostics}]),
            "04546ad8a5197af4f452e037359b25349ad1d427fc5b63ceec83cb90cd4f5e95")
        self.assertEqual(
            digest_of([p for p in RUNTIME_PROFILES if p.capability_id != diagnostics]),
            "ab873903694e4236612f18e5a9740f8b80f97475630d410bd37eb059c6a96940")
        self.assertEqual(
            digest_of(RUNTIME_PROFILES),
            "77df0b3232b036b139da24a3790f5d7b4658d545cb9e75b246584df0b712cf63")
        self.assertEqual(LEGACY_PROBE_PROFILE.contract_fingerprint,
                         "sha256:017d6f12f0363f71385cece5bd72f9f8ddfc9adfec8787026411fe9933d1115a")
        self.assertEqual(CHILD_DEVICES.contract_fingerprint,
                         "sha256:c2706d08f75ecef2a7d37265df6eddb03f95bc97d87a08d8632f861202594f46")
        self.assertEqual(NAME_PARTS.contract_fingerprint,
                         "sha256:8dad86e454ca58ae558c9229ebd0fd7b748a3a2ff2a9bbb860a1f97a71eaee6b")

    async def test_an_excluded_capability_needs_a_matching_signed_reference(self):
        excluded = "core.created_helper_delete_operation"
        with patch.object(registry_module, "CAPABILITY_CHECK_EXCLUSIONS", frozenset({excluded})):
            await self.publish()
            await self.reconcile()
            self.assertEqual(self.admitted(),
                             {p.capability_id for p in RUNTIME_PROFILES} - {excluded})
            # A stale reference does not satisfy it either.
            entry = listed_entry(UNLISTED)
            next(c for c in entry["capabilities"] if c["capability_id"] == excluded)[
                "contract_fingerprint"] = "sha256:" + "6" * 64
            await self.publish([entry])
            self.assertNotIn(excluded, {s.capability_ids[0] for s in self.registry.selections(UNLISTED)})
            # An exact signed reference admits it.
            await self.publish([listed_entry(UNLISTED)])
            await self.reconcile()
            self.assertEqual(self.admitted(), {p.capability_id for p in RUNTIME_PROFILES})
            # A denial still beats the exact reference.
            await self.publish([], revocations=[core_revocation(UNLISTED)])
            self.assertTrue(all(s.status is CoreAuthorityStatus.DENY_ONLY
                                for s in self.registry.selections(UNLISTED)))


class OperationalPinsUnaffectedTests(unittest.TestCase):
    """The lifecycle and backup providers gate on the ha-mcp version, never on Core."""

    def test_operational_gates_key_on_the_upstream_version_and_not_on_core_selection(self):
        base = ROOT / "hass_mcp_engineering_beta/ha_mcp_engineering/providers"
        # HAMCP-644: backup create no longer has an ha-mcp gate (native
        # provider); only the add-on-restart lifecycle provider keeps one.
        for name, provider in (("operational_lifecycle.py", "lifecycle"),):
            source = (base / name).read_text()
            with self.subTest(file=name):
                self.assertIn("registry.by_version.get(catalog.server_version)", source)
                self.assertIn('self._fail("upstream_version_mismatch", dispatched=False)', source)
                self.assertIn(f'release.provider_disposition("{provider}") != "admitted"', source)
                self.assertNotIn("CoreReleaseRegistry", source)
                self.assertNotIn("ha_core_readmission.registry", source)
                self.assertNotIn(".selections(", source)


class FourOperationalWritesTests(AdmissionBase):
    """D31 ("Pins c", Josh, 2026-12-06) records the landed behaviour for 2.15.

    Backup creation, controlled reload, add-on restart and HA restart share the
    F3 lease with the automation, script and helper writes. Core carries no
    exact-version pin for them: an unlisted, not-held Core with a fresh signed
    registry grants the Core lease on capability checks, a held or revoked Core
    grants nothing, and only the ha-mcp provider gate (9.2.0 holds backup)
    remains. Notify posts with no Core check at all. HAMCP-630 (2.16) decides
    whether these four need a Core pin and how.
    """

    FOUR = (
        ("create_full_home_assistant_backup", "create_full_backup"),
        ("reload_home_assistant_configuration_domain", "controlled_reload"),
        ("restart_installed_home_assistant_addon", "restart_addon"),
        ("restart_home_assistant_core", "restart_home_assistant"),
    )
    WRITES_ADMITTED_WITH_THEM = (
        ("create_automation_configuration", "create_automation_configuration"),
        ("update_script_configuration", "update_script_configuration"),
        ("update_input_number_configuration", "update_input_number_configuration"),
    )
    LEASE = {"core.f3_mutation_verification",
             "core.governed_configuration_operation"}

    @staticmethod
    def prepared(identity):
        from types import SimpleNamespace
        return SimpleNamespace(capability_id=identity[0], operation=identity[1])

    def test_no_capability_is_excluded_so_nothing_pins_the_four_on_core(self):
        self.assertEqual(registry_module.CAPABILITY_CHECK_EXCLUSIONS, frozenset())

    def test_the_four_share_the_lease_of_the_ordinary_configuration_writes(self):
        from ha_mcp_engineering.ha_core_readmission.routes import f3_requirements
        for identity in (*self.FOUR, *self.WRITES_ADMITTED_WITH_THEM):
            with self.subTest(identity=identity):
                self.assertEqual(
                    set(f3_requirements(self.prepared(identity))), self.LEASE)

    async def test_an_unlisted_not_held_core_grants_the_core_lease_for_the_four(self):
        await self.publish()
        await self.reconcile()
        self.assertTrue(self.LEASE <= self.admitted())
        self.assertEqual(self.reasons(self.LEASE), {c: CHECKS for c in self.LEASE})
        for identity in (*self.FOUR, *self.WRITES_ADMITTED_WITH_THEM):
            with self.subTest(identity=identity):
                decision = self.core.acquire_f3_decision(self.prepared(identity))
                self.assertTrue(decision.requirements_admitted)

    async def test_a_held_or_revoked_core_grants_the_four_nothing(self):
        await self.publish(revocations=[core_revocation(UNLISTED)])
        await self.reconcile()
        for identity in self.FOUR:
            with self.subTest(identity=identity):
                decision = self.core.acquire_f3_decision(self.prepared(identity))
                self.assertFalse(decision.requirements_admitted)
                self.assertIsNone(decision.authority)

    async def test_without_a_fresh_registry_the_four_are_not_admitted(self):
        await self.publish()
        self.now = NOW + timedelta(days=400)
        await self.reconcile()
        for identity in self.FOUR:
            with self.subTest(identity=identity):
                self.assertFalse(
                    self.core.acquire_f3_decision(self.prepared(identity))
                    .requirements_admitted)

    # The 20 ids listed in ADR-025, CORE_RELEASE_REGISTRY.md and design section 6.
    DOCUMENTED_MUTATION_CAPABLE = frozenset({
        "core.typed_helper_operation",
        "core.f3_mutation_verification",
        "core.governed_configuration_operation",
        "core.typed_fan_operation",
        "core.typed_power_operation",
        "core.typed_helper_value_operation",
        "core.entity_registry_metadata_operation",
        "core.entity_registry_availability_operation",
        "core.entity_assistant_exposure_operation",
        "core.label_registry_operation",
        "core.configuration_delete_operation",
        "core.config_entry_helper_options_operation",
        "core.typed_input_select_option_operation",
        "core.dashboard_metadata_operation",
        "core.dashboard_configuration_operation",
        "core.scene_configuration_operation",
        "core.device_configuration_entity_operation",
        "core.scene_create_delete_operation",
        "core.created_helper_delete_operation",
        "core.storage_collection_helper_configuration_operation",
    })

    def test_twenty_runtime_profiles_are_mutation_capable_and_admitted_on_checks(self):
        capable = {p.capability_id for p in RUNTIME_PROFILES
                   if p.capability_class.mutation_capable}
        self.assertEqual(len(RUNTIME_PROFILES), 41)  # HAMCP-711: + integration diagnostics read
        self.assertEqual(len(self.DOCUMENTED_MUTATION_CAPABLE), 20)
        self.assertEqual(capable, self.DOCUMENTED_MUTATION_CAPABLE)
        self.assertTrue(self.LEASE <= capable)

    def test_notify_posts_with_no_core_version_check(self):
        source = (ROOT / "hass_mcp_engineering_beta/ha_mcp_engineering/governance"
                  / "approval_notifications.py").read_text()
        self.assertIn("/services/notify/{}", source)
        for needle in ("ha_core_readmission", "CoreReleaseRegistry", ".selections(",
                       "core_version", "server_version"):
            with self.subTest(needle=needle):
                self.assertNotIn(needle, source)


class DelegatedCompatibilityTests(unittest.TestCase):
    """G8 (Core half): a missing probe profile is never a pass."""

    def test_none_profile_refuses_every_device_dependent_tool(self):
        for tool in sorted(DEVICE_DEPENDENT_DELEGATED_TOOLS):
            for core in ("2026.9.2", "2026.11.3", UNLISTED, None):
                for adapter in ("8.5.0", "9.1.2", "9.2.0", None):
                    with self.subTest(tool=tool, core=core, adapter=adapter):
                        self.assertEqual(delegated_provider_compatibility(
                            tool_name=tool, core_version=core, adapter_version=adapter),
                            (False, "ha_mcp_child_device_contract_unproven"))
                        self.assertEqual(delegated_provider_compatibility(
                            tool_name=tool, core_version=core, adapter_version=adapter,
                            probe_profile=None),
                            (False, "ha_mcp_child_device_contract_unproven"))

    def test_the_compiled_version_table_is_not_a_fallback_for_a_missing_profile(self):
        compiled_core = "2026.9.1"
        self.assertIsNotNone(compiled_probe_profile(compiled_core))
        self.assertEqual(delegated_provider_compatibility(
            tool_name=DEVICE_TOOL, core_version=compiled_core, adapter_version="9.2.0"),
            (False, "ha_mcp_child_device_contract_unproven"))

    def test_other_tools_and_non_strict_profiles_are_unchanged(self):
        self.assertEqual(delegated_provider_compatibility(
            tool_name="ha_get_state", core_version=UNLISTED, adapter_version="9.2.0"), (True, None))
        self.assertEqual(delegated_provider_compatibility(
            tool_name=DEVICE_TOOL, core_version="2026.8.0", adapter_version="9.2.0",
            probe_profile=LEGACY_PROBE_PROFILE), (True, None))
        for profile in (CHILD_DEVICES, NAME_PARTS):
            self.assertEqual(delegated_provider_compatibility(
                tool_name=DEVICE_TOOL, core_version=UNLISTED, adapter_version="9.2.0",
                probe_profile=profile), (True, None))
            self.assertEqual(delegated_provider_compatibility(
                tool_name=DEVICE_TOOL, core_version=UNLISTED, adapter_version="7.0.0",
                probe_profile=profile), (False, "ha_mcp_child_device_contract_unproven"))


if __name__ == "__main__":
    unittest.main()
