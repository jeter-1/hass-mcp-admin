"""HAMCP-329/298 dormant created-object Core profiles: design §5 proving tests.

``core.scene_create_delete_operation`` and ``core.created_helper_delete_operation``
are runtime-only, mutation-capable profiles.  They are dormant until the
combined 2.6 signing (design PR #395, seq 18) references them in the
2026.11.0 entry.  HAMCP-437: that signing is intended (design §0 H1) and the
committed trust root is now the sequence-18 journal, so test 1 treats the two
new references like ADDED_AFTER_PIN.  These tests prove the additive-profile
claims of
``docs/HAMCP_329_298_SCENE_CREATE_AND_CREATE_ROLLBACK_DESIGN.md`` §5:

1. every existing runtime profile keeps its exact reference, compared with
   the retained owner-signed references for every carried Core release;
2. an extended registry entry (the two new references, plus an unknown
   future reference) keeps every existing admission;
3. an entry without the two new references (sequence 18 now signs both for
   2026.11.0) admits every existing capability exactly as before and withholds
   only the new identities (pending admission, zero Home Assistant requests);
4. older Core releases never admit the new profiles from the extended
   registry, which extends only the 2026.11.0 entry;
5. probe fingerprints are unchanged.

Signed admission uses the test-only ephemeral ``CoreSigner`` key only.
"""

from __future__ import annotations

from copy import deepcopy
import hashlib
import json
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "hass_mcp_engineering_beta"), str(ROOT / "tests"), str(ROOT)]

from core_registry_fixtures import CoreSigner, core_entry, NOW  # noqa: E402
from support.core_gate import reconcile_through_gate  # noqa: E402
from ha_mcp_engineering.ha_core_readmission import profiles as core_profiles  # noqa: E402
from ha_mcp_engineering.ha_core_readmission.models import CORE_IDENTITY, CoreCapabilityClass  # noqa: E402
from ha_mcp_engineering.ha_core_readmission.probe_profiles import (  # noqa: E402
    CHILD_DEVICE_NAME_PARTS_PROBE_PROFILE as OCTOBER,
    known_probe_profile,
)
from ha_mcp_engineering.ha_core_readmission.profiles import (  # noqa: E402
    CORE_CAPABILITY_PROFILES,
    CORE_CREATED_OBJECT_PROFILES,
    CORE_RUNTIME_CAPABILITY_PROFILES,
)
from ha_mcp_engineering.ha_core_readmission.registry import CoreReleaseRegistry  # noqa: E402
from ha_mcp_engineering.ha_core_readmission.routes import (  # noqa: E402
    CONFIGURATION_DELETE_PROFILE,
    CREATED_HELPER_DELETE_PROFILE,
    F3_ENTRY_ADMISSION_PROFILES,
    SCENE_CONFIGURATION_PROFILE,
    SCENE_CONFIGURATION_TOOL,
    SCENE_CREATE_DELETE_PROFILE,
    f3_requirements,
    static_tool_requirements,
)
from ha_mcp_engineering.ha_core_readmission.runtime import CoreRuntime  # noqa: E402
from ha_mcp_engineering.ha_core_readmission.source import capability_evidence_for_probes  # noqa: E402
from support.core_signed_reference_required import signed_reference_required

REFERENCE_KEYS = ("capability_id", "profile_id", "profile_version", "adapter_id", "contract_fingerprint")
NEW = (SCENE_CREATE_DELETE_PROFILE, CREATED_HELPER_DELETE_PROFILE)
# Runtime profiles added after EXISTING_REFERENCES_SHA256 was taken; test 1
# leaves them out so the release-tip digest keeps proving the same 35.
# HAMCP-231: its full fingerprint is pinned by PINNED_FINGERPRINT in
# tests/test_hamcp231_thread_matter_topology.py
# (ContractTests.test_profile_is_runtime_only_semantic_read_without_fallback).
# HAMCP-346: the storage-helper settings profile likewise; PINNED_FINGERPRINT
# in tests/test_hamcp346_storage_helper_edits.py pins it in full.
# HAMCP-641: the native dashboard configuration profile likewise; its contract
# is pinned in tests/test_hamcp641_native_dashboard_save.py.
# HAMCP-711: the integration diagnostics read likewise; PINNED_FINGERPRINT in
# tests/test_hamcp711_integration_diagnostics.py pins it in full.
ADDED_AFTER_PIN = (
    "core.thread_matter_topology_read",
    "core.storage_collection_helper_configuration_operation",
    "core.dashboard_configuration_operation",
    "core.integration_diagnostics_read",
)
SIGNED_REGISTRY = ROOT / "upstream-trust" / "ha-core-release-registry.json"
TARGET_CORE = "2026.11.0"
OLDER_CORES = ("2026.10.0", "2026.10.1", "2026.10.3")
# HAMCP-462: the sequence-19 signing adds 2026.11.3 with the same references
# as TARGET_CORE, so it names the new profiles too.
NEWER_CORES = ("2026.11.3",)
# Computed from this branch's compiled contracts.  A change to either
# contract text moves its fingerprint and must be re-reported for signing.
PINNED = {
    SCENE_CREATE_DELETE_PROFILE: (
        "core_scene_create_delete_operation_v1",
        "compiled-core-scene-create-delete-operation-v1",
        "sha256:93378ae0385528f16deb977a985b778ba2dd2d39be6f5cb397ef74f2060a400d",
    ),
    CREATED_HELPER_DELETE_PROFILE: (
        "core_created_helper_delete_operation_v1",
        "compiled-core-created-helper-delete-operation-v1",
        "sha256:3f2e681310a009a4fc853af6fa24f8eca1c671c7dd75bddbbc8b403fec9cdbf4",
    ),
}
# sha256 of the canonical JSON of the 35 runtime references that exist at
# the release/2.6.0 tip fcd6973f, in tuple order: the 33 of the base 8e19b401
# (their own digest is still 65f3a135...f66d) followed by the HAMCP-134 and
# HAMCP-297 references.  Computed from the tip's source, pinned here, never
# derived from this branch.
EXISTING_REFERENCES_SHA256 = "65c55c085f924b53f0311fc908c1feb0e2c252c5a4786e37a7db84fa7c72ea2d"


def reference(profile) -> dict:
    return {key: profile.to_mapping()[key] for key in REFERENCE_KEYS}


def existing_profiles() -> tuple:
    return tuple(p for p in CORE_RUNTIME_CAPABILITY_PROFILES if p.capability_id not in NEW)


def canonical(value) -> bytes:
    return json.dumps(value, sort_keys=True, separators=(",", ":")).encode("utf-8")


def signed_tip_entries() -> list[dict]:
    registry = json.loads(SIGNED_REGISTRY.read_text(encoding="utf-8"))
    tip = max(registry["envelopes"], key=lambda item: item["sequence"])
    return tip["entries"]


class ProfileContractTests(unittest.TestCase):
    def test_new_profiles_are_runtime_only_mutation_capable_and_pinned(self):
        self.assertEqual(tuple(p.capability_id for p in CORE_CREATED_OBJECT_PROFILES), NEW)
        compiled = {p.capability_id for p in CORE_CAPABILITY_PROFILES}
        for profile in CORE_CREATED_OBJECT_PROFILES:
            with self.subTest(capability=profile.capability_id):
                self.assertIn(profile, CORE_RUNTIME_CAPABILITY_PROFILES)
                self.assertNotIn(profile.capability_id, compiled)
                self.assertTrue(profile.capability_class.mutation_capable)
                self.assertTrue(profile.capability_class.semantic)
                self.assertEqual(profile.profile_version, 1)
                self.assertEqual(
                    (profile.profile_id, profile.adapter_id, profile.contract_fingerprint),
                    PINNED[profile.capability_id],
                )
        self.assertIs(
            CORE_CREATED_OBJECT_PROFILES[0].capability_class,
            CoreCapabilityClass.SCENE_CREATE_DELETE_OPERATION,
        )
        self.assertIs(
            CORE_CREATED_OBJECT_PROFILES[1].capability_class,
            CoreCapabilityClass.CREATED_HELPER_DELETE_OPERATION,
        )

    def test_1_existing_references_are_byte_identical(self):
        existing = [reference(p) for p in existing_profiles() if p.capability_id not in ADDED_AFTER_PIN]
        self.assertEqual(len(existing), 35)
        self.assertEqual(hashlib.sha256(canonical(existing)).hexdigest(), EXISTING_REFERENCES_SHA256)
        # Compared, never trusted: every retained owner-signed reference at
        # the registry tip equals its compiled profile, for every carried
        # Core release.  HAMCP-437: the sequence-18 signing (design §0 H1)
        # names the new profiles in the TARGET_CORE entry only; NEW and
        # ADDED_AFTER_PIN are compared with their own compiled references.
        # HAMCP-462: sequence 19 also names them in NEWER_CORES.
        compiled = {p.capability_id: reference(p) for p in CORE_RUNTIME_CAPABILITY_PROFILES}
        versions = []
        for entry in signed_tip_entries():
            versions.append(entry["version"])
            with self.subTest(version=entry["version"]):
                for item in entry["capabilities"]:
                    self.assertEqual(item, compiled[item["capability_id"]])
                named = {item["capability_id"] for item in entry["capabilities"]} & set(NEW)
                self.assertEqual(named, set(NEW) if entry["version"] in (TARGET_CORE, *NEWER_CORES) else set())
        self.assertEqual(versions, [*OLDER_CORES, TARGET_CORE, *NEWER_CORES])

    def test_4_older_compiled_releases_never_carry_the_new_profiles(self):
        for version, _commit, _digest in core_profiles.SUPPORTED_CORE_RELEASES:
            with self.subTest(version=version):
                self.assertFalse(set(NEW) & {
                    capability
                    for item in core_profiles.compiled_exact_authority(version)
                    for capability in item.capability_ids
                })

    def test_5_probe_fingerprints_are_unchanged(self):
        for entry in signed_tip_entries():
            with self.subTest(version=entry["version"]):
                probe = known_probe_profile(entry["probe_profile_id"], entry["probe_profile_sha256"])
                self.assertIsNotNone(probe)
                self.assertEqual(probe.contract_fingerprint, entry["probe_profile_sha256"])


class RouteTests(unittest.TestCase):
    def prepared(self, identity: str):
        return SimpleNamespace(
            capability_id=identity, capability_identity=identity, operation=identity,
            target={"target_type": "synthetic", "target_id": "synthetic"},
        )

    def test_new_identities_map_only_to_their_profile(self):
        expected = {
            "create_scene_configuration_configuration": SCENE_CREATE_DELETE_PROFILE,
            "capture_created_scene_identity": SCENE_CREATE_DELETE_PROFILE,
            "delete_created_scene_configuration": SCENE_CREATE_DELETE_PROFILE,
            "capture_created_input_boolean_identity": CREATED_HELPER_DELETE_PROFILE,
            "capture_created_input_number_identity": CREATED_HELPER_DELETE_PROFILE,
            "delete_created_input_boolean": CREATED_HELPER_DELETE_PROFILE,
            "delete_created_input_number": CREATED_HELPER_DELETE_PROFILE,
            # Automation/script capture reads are already in delete v1.
            "capture_created_automation_identity": CONFIGURATION_DELETE_PROFILE,
            "capture_created_script_identity": CONFIGURATION_DELETE_PROFILE,
        }
        for identity, profile in expected.items():
            with self.subTest(identity=identity):
                requirements = set(f3_requirements(self.prepared(identity)))
                self.assertIn(profile, requirements)
                self.assertNotIn("core.unsupported_f3_operation", requirements)
                self.assertFalse((set(NEW) - {profile}) & requirements)
        # The scene update identity is unchanged: never the new profile.
        update = set(f3_requirements(self.prepared("update_scene_configuration_configuration")))
        self.assertIn(SCENE_CONFIGURATION_PROFILE, update)
        self.assertFalse(set(NEW) & update)
        # A near-miss identity is unsupported, not routed to a new profile.
        near = set(f3_requirements(self.prepared("delete_created_input_select")))
        self.assertIn("core.unsupported_f3_operation", near)
        self.assertFalse(set(NEW) & near)

    def test_scene_tool_requires_the_new_profile_only_for_create(self):
        self.assertEqual(
            static_tool_requirements(SCENE_CONFIGURATION_TOOL, {"action": "create", "scene_id": "x"}),
            (SCENE_CREATE_DELETE_PROFILE,),
        )
        for arguments in ({"scene_id": "x"}, {"action": "update", "scene_id": "x"}, {}):
            with self.subTest(arguments=arguments):
                self.assertNotIn(
                    SCENE_CREATE_DELETE_PROFILE,
                    static_tool_requirements(SCENE_CONFIGURATION_TOOL, arguments),
                )
        self.assertLessEqual(set(NEW), F3_ENTRY_ADMISSION_PROFILES)


@signed_reference_required
class SignedSelectionTests(unittest.IsolatedAsyncioTestCase):
    """Test-only signer; one synthetic Core whose version each test selects."""

    async def asyncSetUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.signer = CoreSigner()
        self.observed = 0

    async def asyncTearDown(self):
        from ha_mcp_engineering.capabilities import replace_dynamic_upstream_capabilities

        replace_dynamic_upstream_capabilities((), {})

    def entry(self, version: str, *, extended: bool, unknown: bool = False) -> dict:
        """The shipped-shape reference set: every existing runtime profile."""

        value = core_entry(version, typed_operations=True)
        value.update(probe_profile_id=OCTOBER.profile_id, probe_profile_sha256=OCTOBER.contract_fingerprint)
        # A journal refuses duplicate image digests; give each release its own.
        value["image_index_digest"] = "sha256:" + hashlib.sha256(version.encode()).hexdigest()
        refs = [reference(p) for p in existing_profiles()]
        if extended:
            refs += [reference(p) for p in CORE_CREATED_OBJECT_PROFILES]
        if unknown:
            refs.append({
                "capability_id": "core.synthetic_future_operation",
                "profile_id": "core_synthetic_future_operation_v1",
                "profile_version": 1,
                "adapter_id": "compiled-core-synthetic-future-operation-v1",
                "contract_fingerprint": "sha256:" + "9" * 64,
            })
        value["capabilities"] = refs
        return value

    async def observe(self, version: str, *entries: dict):
        from tests.test_core_2026_10_device_registry import probe_inputs

        # One fresh registry (and cache) per observation: each scenario is a
        # separate first-boot authority, never a sequence replacement.
        self.observed += 1
        raw = self.signer.journal_raw(entries=list(entries), revocations=[], generated_at=NOW)

        async def fetch(*_args):
            return raw

        registry = CoreReleaseRegistry(
            enabled=True, public_key=self.signer.public_key_base64,
            cache_path=Path(self.tmp.name) / f"registry-{self.observed}.json",
            fetcher=fetch, now=lambda: NOW,
        )
        self.assertTrue(await registry.refresh())
        core = CoreRuntime()

        class Source:
            async def capture_core_snapshot(self):
                # HAMCP-711: Core's diagnostics component is loaded, so the
                # existing integration diagnostics read has its evidence too.
                evidence = capability_evidence_for_probes(
                    **probe_inputs(registry.probe_profile_for(version), version=version, diagnostics=True))
                return {"identity": CORE_IDENTITY, "connected": True, "authenticated": True,
                        "session_id": "synthetic-created-object-core",
                        "rest_config": {"version": version},
                        "websocket_auth_ok": {"type": "auth_ok", "ha_version": version},
                        "websocket_get_config": {"version": version},
                        "capability_evidence": evidence}

        core.configure(object(), source=Source(), release_registry=registry)
        health = await reconcile_through_gate(core)
        return core, health

    def admitted(self, core) -> set[str]:
        return set(core.health_snapshot()["compatible_capabilities"])

    async def test_3_shipped_reference_set_admits_existing_and_withholds_only_the_new(self):
        core, health = await self.observe(TARGET_CORE, self.entry(TARGET_CORE, extended=False))
        existing = {p.capability_id for p in existing_profiles()}
        self.assertEqual(self.admitted(core), existing)
        self.assertEqual(health["compatible_count"], len(existing))
        self.assertEqual(health["withheld_count"], 2)
        withheld = {item["capability_id"]: item for item in health["unavailable_capabilities"]}
        self.assertEqual(set(withheld), set(NEW))
        for capability in NEW:
            with self.subTest(capability=capability):
                self.assertEqual(withheld[capability]["reason_code"], "positive_authority_missing")
                self.assertIs(core.route_status((capability,))["available"], False)
                self.assertIsNone(core.acquire((capability,)))
        # Existing capabilities, including scene update and automation/script
        # delete (which also serves their create rollback), stay admitted.
        for capability in (SCENE_CONFIGURATION_PROFILE, CONFIGURATION_DELETE_PROFILE):
            self.assertIs(core.route_status((capability,))["available"], True)
        self.assertEqual(health["fallback_count"], 0)

    async def test_3_scene_create_is_refused_before_any_home_assistant_request(self):
        import tests.test_hamcp069a_entity_metadata_readmission as readmission

        core, _health = await self.observe(TARGET_CORE, self.entry(TARGET_CORE, extended=False))
        gateway, app = readmission.gateway_for(core)
        create = {"action": "create", "config_id": "synthetic_evening", "name": "Evening",
                  "entities": {"light.synthetic": {"state": "on"}}}
        body = await readmission.call(gateway, SCENE_CONFIGURATION_TOOL, create)
        # The create is gated by its own profile, not the admitted update
        # profile: it is refused as pending admission before the request is
        # validated: no plan, no Core lease, no dispatch, no Home Assistant
        # request.
        self.assertIn(b"CoreCapabilityUnavailable", body)
        self.assertIn(b'\\"reason_code\\": \\"pending_signed_registry_admission\\"', body)
        self.assertIn(b'\\"core_capability\\": \\"core.scene_create_delete_operation\\"', body)
        self.assertIn(b'\\"plan_created\\": false', body)
        self.assertIn(b'\\"provider_dispatch_occurred\\": false', body)
        self.assertEqual(app.calls, [])
        self.assertEqual(core.health_snapshot()["issued_lease_count"], 0)
        # The existing update request on the same tool is unaffected.
        update = {key: value for key, value in create.items() if key != "action"}
        body = await readmission.call(gateway, SCENE_CONFIGURATION_TOOL, update)
        self.assertNotIn(b"CoreCapabilityUnavailable", body)
        self.assertEqual(len(app.calls), 1)

    async def test_2_extended_entry_keeps_existing_admission_and_admits_the_new(self):
        shipped, shipped_health = await self.observe(TARGET_CORE, self.entry(TARGET_CORE, extended=False))
        core, health = await self.observe(
            TARGET_CORE, self.entry(TARGET_CORE, extended=True, unknown=True))
        self.assertEqual(self.admitted(core), self.admitted(shipped) | set(NEW))
        self.assertEqual(health["compatible_count"], shipped_health["compatible_count"] + 2)
        self.assertEqual(health["withheld_count"], 0)
        for capability in NEW:
            self.assertIs(core.route_status((capability,))["available"], True)

    async def test_4_older_cores_never_admit_from_the_extended_registry(self):
        for version in OLDER_CORES:
            with self.subTest(version=version):
                entries = (self.entry(TARGET_CORE, extended=True), self.entry(version, extended=False))
                core, health = await self.observe(version, *entries)
                self.assertFalse(set(NEW) & self.admitted(core))
                self.assertEqual(self.admitted(core), {p.capability_id for p in existing_profiles()})
                for capability in NEW:
                    self.assertIsNone(core.acquire((capability,)))

    async def test_4_tampered_new_reference_stays_withheld(self):
        entry = self.entry(TARGET_CORE, extended=True)
        for item in entry["capabilities"]:
            if item["capability_id"] in NEW:
                item["contract_fingerprint"] = "sha256:" + "0" * 64
        core, _health = await self.observe(TARGET_CORE, entry)
        self.assertFalse(set(NEW) & self.admitted(core))


if __name__ == "__main__":
    unittest.main()
