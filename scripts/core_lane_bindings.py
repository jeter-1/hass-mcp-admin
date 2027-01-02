"""The one reviewed list of exact disposable Core bindings (CI-only, HAMCP-159).

Every executable consumer reads this list: support-window validation
(``scripts/support_window.py``), the disposable lane helpers
(``scripts/core_registry_contract_lane.py``) and the real-HA contract dispatcher
(``scripts/real_ha_contract_tests.py``). There is no second version list.

Rotating Cores that are already listed (candidate -> current -> rollback) edits
only ``ci/support-window.yaml``. A brand-new Core is added here, as one deliberate
review step, with its exact image index digest. The window never derives or
supplies a binding: a window Core without a lane binding here is refused before
any matrix is generated. Never imported by the Engineering runtime.
"""

from __future__ import annotations

from dataclasses import dataclass
import os

CHILD_DEVICES = "child_devices"
CHILD_DEVICE_NAME_PARTS = "child_device_name_parts"
DEVICE_REGISTRIES = frozenset({CHILD_DEVICES, CHILD_DEVICE_NAME_PARTS})
CHILD_CONSUMERS = frozenset({"8.5.0", "9.2.0"})


@dataclass(frozen=True)
class CoreBinding:
    """Reviewed contract semantics for one exact Core release."""

    # Exact multi-architecture image index digest of the disposable lane, or None
    # when the release has the child-device contract but no disposable lane (and
    # therefore can never occupy a support-window slot).
    image_index_digest: str | None
    device_registry: str
    typed_operations: bool
    child_consumer: str
    http_storage_version: int = 2

    @property
    def lane(self) -> bool:
        return self.image_index_digest is not None


REVIEWED_CORE_BINDINGS = {
    # HAMCP-444: 2026.9.4 is retired; the dashboard lane runs on 2026.11.3.
    # HAMCP-437 (I2b): 2026.10.0 and 2026.10.1 are kept only for the seq-15 offline
    # acceptance test until HAMCP-367 reworks the seq-15 window; D4 deviation
    # approved by Josh 2026-11-20. Test-only: no support-window slot uses them.
    "2026.10.0": CoreBinding("sha256:1b64d38f38d922bf9d59336451fd6453e1d614f934456af4ee3d2a51061be3a4",
                             CHILD_DEVICE_NAME_PARTS, True, "8.5.0"),
    "2026.10.1": CoreBinding("sha256:130241f28d01fa80dfa3b44f7d89781c188d8642ecab9024f079f19f9f82baa0",
                             CHILD_DEVICE_NAME_PARTS, True, "8.5.0"),
    # HAMCP-222: device registry, entity registry and every other Core file the
    # contracts read are byte-identical to 2026.10.1 (exact-source review).
    "2026.10.3": CoreBinding("sha256:407b89cd11a8cb67d388d21739a226c74acbbebe1ac59e3b83b11b43ce76b98f",
                             CHILD_DEVICE_NAME_PARTS, True, "8.5.0"),
    # HAMCP-280: exact stable target; applicability evidence is reviewed separately.
    # HAMCP-437 (I2b ruling 2): the child consumer is ha-mcp 9.2.0; every 9.2.0
    # file on the child-consumer paths was reviewed against 8.5.0 (exact source).
    "2026.11.0": CoreBinding("sha256:c6c1ca9931036bf3a2c4cc088d8db25dfea3b33935a5ecc83c40349462e2f69e",
                             CHILD_DEVICE_NAME_PARTS, True, "9.2.0", http_storage_version=3),
    # HAMCP-489: O3 against 2026.11.0 differs in seven contract-read files, each with
    # a source judgment (docs/evidence/hamcp489); the device and entity registries,
    # the HTTP config store and storage are byte-identical, so semantics carry over.
    "2026.11.3": CoreBinding("sha256:24e541ddae5818bf8eb27898b9ba00d0c344a655aa5097e9e9bd4b19356be847",
                             CHILD_DEVICE_NAME_PARTS, True, "9.2.0", http_storage_version=3),
    # HAMCP-636: the production Core. The HTTP config store stays storage version 3
    # (minor 1 -> 2 adds ssl_peer_certificate_remote); the device and entity registry
    # storage versions are unchanged. The binding-relevant differing files are judged in
    # docs/evidence/hamcp636; the other differing files have no per-file judgment there and
    # are covered only by the Cursor C2 command-level diff cited in that README.
    "2026.12.0": CoreBinding("sha256:c9919da0a62f34530d1c640e15c4ec145e86360e22c30d6c55fb59304824f6b6",
                             CHILD_DEVICE_NAME_PARTS, True, "9.2.0", http_storage_version=3),
    # HAMCP-663: the production Core after 2026.12.0. O3 against 2026.12.0 differs in four
    # contract-read files (light/services.yaml, template/cover.py, const.py, helpers/json.py),
    # none of them a device or entity registry, the HTTP config store or storage module, so the
    # 2026.12.0 semantics carry over (docs/evidence/hamcp663).
    "2026.12.1": CoreBinding("sha256:fabc5f84d03dec802ed41cf744f6b66440d5b02a93ab5760d30e6b18d0abd630",
                             CHILD_DEVICE_NAME_PARTS, True, "9.2.0", http_storage_version=3),
    # HAMCP-698: the production Core after 2026.12.1. O3 against 2026.12.1 differs in two
    # contract-read files (cloud/google_config.py, const.py), neither a device or entity
    # registry, the HTTP config store or storage module, so the 2026.12.1 semantics carry
    # over (docs/evidence/hamcp698).
    "2026.12.2": CoreBinding("sha256:03c0f60f78b6957be16883a996aca11ba3b8bb9cdde4110e6f926a85cdcb2c6d",
                             CHILD_DEVICE_NAME_PARTS, True, "9.2.0", http_storage_version=3),
    # HAMCP-867: O3 against 2026.12.2 differs in eight contract-read files (conversation/chat_log.py,
    # marketplace/repositories/base.py, matter/lock.py, template/config.py, zha/__init__.py,
    # zwave_js/helpers.py, const.py, core.py), none of them a device or entity registry, the HTTP
    # config store or storage module, so the 2026.12.2 semantics carry over (docs/evidence/hamcp867).
    "2026.12.3": CoreBinding("sha256:fa89e5dd48140095bf5294949a4c8fdf5fd1bcf25bd2ef5b94638a68a140bbae",
                             CHILD_DEVICE_NAME_PARTS, True, "9.2.0", http_storage_version=3),
    # HAMCP-950: O3 against 2026.12.3 differs in one contract-read file, const.py (PATCH_VERSION), so
    # the 2026.12.3 semantics carry over (docs/evidence/hamcp950).
    "2026.12.4": CoreBinding("sha256:c3df3045f5b54ba0d889fe0f584284fb0c0feb249e2cfd93c1908e831d6cbfea",
                             CHILD_DEVICE_NAME_PARTS, True, "9.2.0", http_storage_version=3),
}


def reviewed_core_binding(version):
    """The exact reviewed binding for ``version``, or None (no prefix or family match)."""

    if not isinstance(version, str):
        return None
    if os.environ.get("CORE_EVIDENCE_CONTEXT"):
        from core_release_evidence import context
        return CoreBinding(**context(version)["binding"])
    binding = REVIEWED_CORE_BINDINGS.get(version)
    if binding is None:
        return None
    if (binding.device_registry not in DEVICE_REGISTRIES or binding.child_consumer not in CHILD_CONSUMERS
            or type(binding.typed_operations) is not bool
            or type(binding.http_storage_version) is not int or binding.http_storage_version not in {2, 3}):
        raise ValueError("malformed reviewed Core binding")
    return binding


def reviewed_lane_binding(version):
    """The binding of an exact Core with a disposable lane, or None."""

    binding = reviewed_core_binding(version)
    return binding if binding is not None and binding.lane else None


def provenance_name(version):
    return "core_" + version.replace(".", "_") + "_lane_provenance.json"
