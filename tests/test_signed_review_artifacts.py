"""Committed review artifacts of the signed and candidate Core extensions (HAMCP-549).

A capability extension's evidence (`core-capability-extension-evidence-v1`)
lists the SHA-256 of each review artifact in `review_artifacts_sha256`, and the
signed entry binds that evidence. The artifacts committed here must keep those
bytes, so each one is pinned by path and SHA-256, grouped by the sequence whose
evidence lists it. The sequence 20 receipt is also checked against the lane's
own verifier, bound to the signing commit.

Offline: no Docker, network, Home Assistant, registry branch or key.
"""
import hashlib
import json
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import created_object_contract_acceptance as acceptance

# (sequence, candidate root commit, extension evidence SHA-256, path, artifact SHA-256).
# Each artifact SHA-256 is listed in that evidence's review_artifacts_sha256.
SEQ17 = ("17", "aa227ce2ba1bdda034311217d5af425b801bde65",
         "f194b7ea53dd80c9947b8c3a33a7fc009e8633b2f6175c2e68d7ec063faf93a8")
SEQ18 = ("18", "957631126bb80cfbec334e5c08375460d1327521",
         "ba20afde22325ae44fe36fb0d750158b3cb057778a0a78a6f4b57f2aa1f0a7c9")
SEQ20 = ("20", "a46d434589ab7538122f5c66070bccac7a636c99",
         "0ce5b3140d48a8539db0dc0db53c72056f97f452a64e22d2b07ae9e6aad8489a")
ARTIFACTS = (
    (*SEQ17, "docs/evidence/hamcp315/README.md",
     "f9e21180ce9589223342fe3eb584559624644e7cce62883e63923935b371eda1"),
    (*SEQ17, "docs/evidence/hamcp315/core-helper-source-hashes.json",
     "078b10c7018b7717bfe2d794c00bba4d5600b338fcb5560ed1e4372b64f73a0e"),
    (*SEQ18, "docs/evidence/hamcp290/lane/marketplace_read.json",
     "a61da63ccedc9989a8c1a02c3cf4880f3323b3a539898c9aca080b937a781037"),
    (*SEQ18, "docs/evidence/hamcp134/lane/security_metadata.json",
     "5e9e0439a40699d5d5e7a52368cf82790cde56dd0787b298b3dfde1810cb706a"),
    (*SEQ18, "docs/evidence/hamcp366/device_configuration_entity.json",
     "710a6aa172ded0dd168eef8b9784456081db0f3f888985ba17a742bc1071f5dc"),
    (*SEQ18, "docs/evidence/hamcp364/lane/scene_create_delete.json",
     "03fef43d9c787762def3786955733b801a5eadf5e428a8bfaab25e52c89b7b8e"),
    (*SEQ18, "docs/evidence/hamcp364/lane/created_helper_delete.json",
     "c54b261f7dd46baa80ee7805c9ec6983e22d5c5ee9202c5a7befc8577cade1bd"),
    (*SEQ18, "docs/evidence/hamcp231/lane/thread_matter_topology.json",
     "6cfb52178627332beab4dc07a9ab34a641d12e93aec523a27fadb055cc2b7393"),
    (*SEQ18, "docs/evidence/hamcp231/lane/thread_matter_topology_a2.json",
     "f36d8c1a82e657de1dd82373eace0372f3ae31c2a1ee7e6fc50330f92913f798"),
    (*SEQ20, "docs/evidence/hamcp346/lane/storage_helper_configuration.json",
     "83f8273a5d7bba67a8142efeca241f4442d6b5288415a0835b94c3603fa54a24"),
)

SEQ20_RECEIPT = ROOT / "docs/evidence/hamcp346/lane/storage_helper_configuration.json"
SEQ20_LANE = "storage_helper_configuration"
SEQ20_CORE = "2026.11.3"
SEQ20_PREDECESSOR_COUNT = 38
# The signing commit (the 2.12.0 merge commit) and its runtime tree.
SIGNING_SOURCE = {"commit": "7508887230e02f385ab5847f8d076e218bd96c2b",
                  "runtime_tree": "6bc6964ae1c03a42fdaa5e5009ac57d9e8706df0"}


def sha256_file(path):
    return hashlib.sha256((ROOT / path).read_bytes()).hexdigest()


class CommittedReviewArtifactPinTests(unittest.TestCase):
    def test_table_is_well_formed(self):
        paths = [row[3] for row in ARTIFACTS]
        hashes = [row[4] for row in ARTIFACTS]
        self.assertEqual(len(paths), len(set(paths)))
        self.assertEqual(len(hashes), len(set(hashes)))
        for sequence, commit, evidence, path, digest in ARTIFACTS:
            with self.subTest(path=path):
                self.assertRegex(commit, r"^[0-9a-f]{40}$")
                self.assertRegex(evidence, r"^[0-9a-f]{64}$")
                self.assertRegex(digest, r"^[0-9a-f]{64}$")
                self.assertTrue(path.startswith("docs/evidence/"))
        self.assertEqual({row[0] for row in ARTIFACTS}, {"17", "18", "20"})

    def test_each_artifact_keeps_its_listed_bytes(self):
        for sequence, _commit, _evidence, path, digest in ARTIFACTS:
            with self.subTest(sequence=sequence, path=path):
                self.assertTrue((ROOT / path).is_file(), path)
                self.assertEqual(sha256_file(path), digest)

    def test_pin_refuses_a_changed_byte(self):
        for _sequence, _commit, _evidence, path, digest in ARTIFACTS:
            raw = bytearray((ROOT / path).read_bytes())
            raw[-1] ^= 0x01
            with self.subTest(path=path):
                self.assertNotEqual(hashlib.sha256(bytes(raw)).hexdigest(), digest)


class Seq20ReceiptBindingTests(unittest.TestCase):
    def setUp(self):
        self.raw = SEQ20_RECEIPT.read_bytes()

    def verify(self, raw):
        with patch.object(acceptance, "engineering_source", return_value=SIGNING_SOURCE):
            return acceptance.verify_result(
                SEQ20_LANE, acceptance.load_receipt(raw),
                core_version=SEQ20_CORE, predecessor_count=SEQ20_PREDECESSOR_COUNT)

    def test_receipt_binds_the_signing_commit(self):
        receipt = json.loads(self.raw)
        self.assertEqual(receipt["result"], "PASS")
        self.assertEqual(receipt["lane"], SEQ20_LANE)
        self.assertEqual(receipt["core"], SEQ20_CORE)
        self.assertEqual(receipt["source_commit"], SIGNING_SOURCE["commit"])
        self.assertEqual(receipt["engineering_source"], SIGNING_SOURCE)
        self.assertEqual(receipt["authority_transition"],
                         [SEQ20_PREDECESSOR_COUNT, SEQ20_PREDECESSOR_COUNT + 1])
        self.assertIs(receipt["cleanup"]["clean"], True)

    def test_lane_verifier_accepts_the_committed_receipt(self):
        self.verify(self.raw)

    def test_lane_verifier_refuses_a_failed_receipt(self):
        receipt = json.loads(self.raw)
        receipt["result"] = "FAIL"
        with self.assertRaises(AssertionError):
            self.verify(acceptance.receipt_bytes(receipt))

    def test_lane_verifier_refuses_another_source(self):
        other = {**SIGNING_SOURCE, "commit": "0" * 40}
        with patch.object(acceptance, "engineering_source", return_value=other):
            with self.assertRaises(AssertionError):
                acceptance.verify_result(
                    SEQ20_LANE, acceptance.load_receipt(self.raw),
                    core_version=SEQ20_CORE, predecessor_count=SEQ20_PREDECESSOR_COUNT)


if __name__ == "__main__":
    unittest.main()
