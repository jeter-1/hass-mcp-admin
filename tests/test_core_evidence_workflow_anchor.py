"""HAMCP-489 offline contracts: Core 2026.11.3 as a new reviewed main anchor over the signed 2026.11.0.

No Docker, network, Home Assistant, GitHub credential or production key. The anchor and journal come
only from committed reviewed data (D5): the 2026.11.3 provenance fixture, its REVIEWED_CORE_BINDINGS
entry and the four per-lane source-hash records. Every new or changed guard has a refusal here, and
2026.11.0's local and renewal paths are shown unchanged.
"""
from dataclasses import asdict, replace
import contextlib
import copy
import hashlib
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tarfile
import tempfile
import types
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "hass_mcp_engineering_beta"), str(ROOT / "scripts")]

import core_created_object_local as created_object  # noqa: E402
import core_device_configuration_local as device  # noqa: E402
import core_evidence_workflow as w  # noqa: E402
import core_helper_value_local as helper  # noqa: E402
import core_lane_bindings  # noqa: E402
import core_lane_host as lane_host  # noqa: E402
import core_lane_proof as proof  # noqa: E402
import core_marketplace_read_local as marketplace  # noqa: E402
import core_release_evidence as e  # noqa: E402
import core_security_metadata_local as security  # noqa: E402
import core_thread_matter_topology_a2_local as a2  # noqa: E402
import core_thread_matter_topology_local as a1  # noqa: E402
import thread_matter_topology_a2_acceptance as a2_acceptance  # noqa: E402
from core_lane_bindings import REVIEWED_CORE_BINDINGS  # noqa: E402

ANCHOR = "2026.11.3"
# The harnesses with no anchor list of their own (HAMCP-778 ruling: A2 and the radio stub lane).
NO_ANCHOR_LIST = {"core_thread_matter_topology_a2_local", "core_radio_stub_lane_local"}
PREDECESSOR = "2026.11.0"
NEXT = "2026.12.0"  # HAMCP-653: the candidate anchor over the signed 2026.11.3
LATEST = "2026.12.1"  # HAMCP-663: the production Core after 2026.12.0, reviewed over the same signed 2026.11.3
NEWEST = "2026.12.2"  # HAMCP-698: the production Core after 2026.12.1, reviewed over the same signed 2026.11.3
CANDIDATE = "2026.12.3"  # HAMCP-867: the candidate after 2026.12.2, reviewed over the same signed 2026.11.3
CURRENT = "2026.12.4"  # HAMCP-950: the production Core after 2026.12.3, reviewed over the same signed 2026.11.3
UNREVIEWED = "2026.12.5"  # a Core with no reviewed binding, lane record or fixture
RUN = {"GITHUB_RUN_ID": "489", "GITHUB_RUN_ATTEMPT": "1", "GITHUB_SHA": "a" * 40}
JOURNAL = ROOT / "upstream-trust/ha-core-release-registry.json"
# HAMCP-549: the exact sequence-19 journal (registry@a6c1606e), the tip these assembly cases were
# written against; sequence 20 extends the signed 2026.11.3 entry, so a 38-reference add over it refuses.
SEQUENCE_19 = ROOT / "docs/evidence/hamcp549/previous-seq19-journal.json"
CORE_SOURCES = ROOT / "docs/evidence/hamcp315/core-sources"
# The exact 2026.11.3 archive, when a local run has it (ignored scratch; never committed).
REAL_ARCHIVE = ROOT / ".artifacts/core-2026.11.3.tar.gz"
# Lanes whose CI source hashes are a per-lane {core_version, source_commit, source_archive_sha256, files} record.
LISTED = (marketplace, security, a1, device)
LANES = (helper, marketplace, security, a1, device, created_object)  # a2's CI context is a1's
# The committed 2026.11.3 records: path, sha256, and the files that differ from the 2026.11.0 sibling.
RECORDS = {
    marketplace: ("docs/evidence/hamcp290/lane/core-marketplace-source-hashes-2026.11.3.json",
                  "42863229650473af9649255ad52ede547d9ead79616fdf1d0d887410f0e4cccf",
                  {"homeassistant/components/marketplace/base.py",
                   "homeassistant/components/marketplace/repositories/base.py", "homeassistant/const.py"}),
    security: ("docs/evidence/hamcp134/lane/core-security-metadata-source-hashes-2026.11.3.json",
               "db8384e78c5418372241770ed3720c16af8ddb93e6a32a4d6f357ab1cfd8ef22", {"homeassistant/core_config.py"}),
    a1: ("docs/evidence/hamcp231/lane/core-thread-matter-source-hashes-2026.11.3.json",
         "fd03a8e356371c7ac9210bd929359cc12ccaffdead62b31f8f1f10f60dbcd2c5", {"homeassistant/const.py"}),
    device: ("docs/evidence/hamcp297/lane/core-device-configuration-source-hashes-2026.11.3.json",
             "a31e3717124369e88c06148e396f8fce2579873ce836f3884c40a3c53778ebca", {"homeassistant/const.py"}),
}
# HAMCP-653: the committed 2026.12.0 records, and the files that differ from the 2026.11.3 sibling.
RECORDS_NEXT = {
    marketplace: ("docs/evidence/hamcp290/lane/core-marketplace-source-hashes-2026.12.0.json",
                  "91671a17f36e3a8bd99b928475bb3a6173688cb7a76c0aedabdf79e31434cbf5", 24),
    security: ("docs/evidence/hamcp134/lane/core-security-metadata-source-hashes-2026.12.0.json",
               "737d62240a5c51c706063d96543fe40f93556f1820d4ac65e5b2f65e33e859d7", 14),
    a1: ("docs/evidence/hamcp231/lane/core-thread-matter-source-hashes-2026.12.0.json",
         "8995567a38cfb8afe1ad2fb91e74fb3f576847d33b1087d5a42a7815bd7c6b16", 18),
    device: ("docs/evidence/hamcp297/lane/core-device-configuration-source-hashes-2026.12.0.json",
             "ccd52fdd24d41dc9d17eb57134deca531e6bf901c49552ec7528e3f587e5501b", 19),
}
# HAMCP-663: the committed 2026.12.1 records, and the files that differ from the 2026.12.0 sibling.
RECORDS_LATEST = {
    marketplace: ("docs/evidence/hamcp290/lane/core-marketplace-source-hashes-2026.12.1.json",
                  "a2faf992a7ef721348ff7cba378f968b28bb0ce1c9cd606020e84dd17dde0f28",
                  {"homeassistant/const.py", "homeassistant/helpers/json.py"}),
    security: ("docs/evidence/hamcp134/lane/core-security-metadata-source-hashes-2026.12.1.json",
               "7728a8f7d0f9780a84a4154c8c0df17f0365546f4dd3749f7f71f4a1665c03c3", {"homeassistant/helpers/json.py"}),
    a1: ("docs/evidence/hamcp231/lane/core-thread-matter-source-hashes-2026.12.1.json",
         "1a7e3b3204dcafcc0db38b52a9d93538e004beb9c7cff61dc2429e651380976f",
         {"homeassistant/const.py", "homeassistant/helpers/json.py"}),
    device: ("docs/evidence/hamcp297/lane/core-device-configuration-source-hashes-2026.12.1.json",
             "d618606a2fd85270a7207ad39f7875876413494474b3cdf92199dfa7c87afe88",
             {"homeassistant/const.py", "homeassistant/helpers/json.py"}),
}
# HAMCP-698: the committed 2026.12.2 records, and the files that differ from the 2026.12.1 sibling.
RECORDS_NEWEST = {
    marketplace: ("docs/evidence/hamcp290/lane/core-marketplace-source-hashes-2026.12.2.json",
                  "0dce5610b0faa1b6084a1de0a8f01fa34d50f4d345e20adb2e0ba039ac9dedd1", {"homeassistant/const.py"}),
    security: ("docs/evidence/hamcp134/lane/core-security-metadata-source-hashes-2026.12.2.json",
               "6f0d82357874a6a4350c8a50251474a678da2209d29e667cdfc73cd3a32485aa", set()),
    a1: ("docs/evidence/hamcp231/lane/core-thread-matter-source-hashes-2026.12.2.json",
         "eb0cbfa2ca01f4e138d8daecd24fea343b685c35a0311022ed8f0e7d5b956409", {"homeassistant/const.py"}),
    device: ("docs/evidence/hamcp297/lane/core-device-configuration-source-hashes-2026.12.2.json",
             "92d89b275f575111f25c382eb508e25baf1274bbea240c4d7e2202af43e6771b", {"homeassistant/const.py"}),
}
# HAMCP-867: the committed 2026.12.3 records, and the files that differ from the 2026.12.2 sibling.
RECORDS_CANDIDATE = {
    marketplace: ("docs/evidence/hamcp290/lane/core-marketplace-source-hashes-2026.12.3.json",
        "ffb198fe11751d85199d5785730053c7d954df0dfa90eaee1d2454a02bb68985", {"homeassistant/components/marketplace/repositories/base.py", "homeassistant/const.py",
                   "homeassistant/core.py"}),
    security: ("docs/evidence/hamcp134/lane/core-security-metadata-source-hashes-2026.12.3.json",
        "ca187e21778e32733f87eab5d07e636ebca369d0bf8cf0cc89944c5714819ce6", set()),
    a1: ("docs/evidence/hamcp231/lane/core-thread-matter-source-hashes-2026.12.3.json",
        "3b2f188306e1320d00a40db1b2628641b07fccc87e255f225b33b8a2495afbd9", {"homeassistant/const.py", "homeassistant/core.py"}),
    device: ("docs/evidence/hamcp297/lane/core-device-configuration-source-hashes-2026.12.3.json",
        "57cd7f93d2a8ff18d391697ef8b7c558f6f7db504bb3234633d8271660dc1348", {"homeassistant/const.py", "homeassistant/core.py"}),
}
# HAMCP-950: the committed 2026.12.4 records, and the files that differ from the 2026.12.3 sibling.
RECORDS_CURRENT = {
    marketplace: ("docs/evidence/hamcp290/lane/core-marketplace-source-hashes-2026.12.4.json",
                  "95456da88b220cc91b3bdabe1dfc18a1bb864e6450dd5b0831c02e7ab34f697e", {"homeassistant/const.py"}),
    security: ("docs/evidence/hamcp134/lane/core-security-metadata-source-hashes-2026.12.4.json",
               "e8e6fff62cc1c54d81bf8cdea9b52e0882e27694cd21aef29944cf67de259359", set()),
    a1: ("docs/evidence/hamcp231/lane/core-thread-matter-source-hashes-2026.12.4.json",
         "91283d7605c678fc1b345fc720082b48bc5c1a8506883eece028d2b26a386ce6", {"homeassistant/const.py"}),
    device: ("docs/evidence/hamcp297/lane/core-device-configuration-source-hashes-2026.12.4.json",
             "2452e2d93d78f1ce372ebcdd8d7ba1aaf245ce5293ebaa85460d94dec3f49719", {"homeassistant/const.py"}),
}
PREFIX = {marketplace: "marketplace", security: "security_metadata", a1: "thread_matter",
          device: "device_configuration", created_object: "created_object"}


class Reached(Exception):
    """Raised by a mock that must not be reached."""


def fixture(version=ANCHOR):
    return e.read_json(ROOT / "tests/fixtures" / core_lane_bindings.provenance_name(version))


def signed(version):
    journal, _ = w.journal(JOURNAL.read_bytes())
    return next(x.to_mapping() for x in journal.accepted.entries if x.version == version)


REAL_JOURNAL = w.journal


def signed_versions(journal):
    return {x.version for x in journal.accepted.entries}


def at_sequence_18(raw):
    """HAMCP-462: sequence 19 signed 2026.11.3 (HAMCP-549: sequence 20 extends it). Prepare cases
    for the unsigned 2026.11.3 anchor read the same verified journal with its sequence-18 envelope
    accepted, as HAMCP-489 saw it."""
    value, key = REAL_JOURNAL(raw)
    assert [x.sequence for x in value.envelopes[:18]] == list(range(1, 19))
    return replace(value, envelopes=value.envelopes[:18]), key


def main_ctx(**changes):
    """The context prepare builds for 2026.11.3: its own main anchor over the signed 2026.11.0."""
    value = {"model": "core-evidence-context-v1", "run": dict(RUN),
             "manifest_sha256": e.digest(e.canonical(e.manifest())), "anchor": ANCHOR,
             "binding": asdict(REVIEWED_CORE_BINDINGS[ANCHOR]), "provenance": fixture(),
             "predecessor": PREDECESSOR, "mode": "main", "proof": None, "fixture": False}
    value.update(changes)
    return value


def renewal_ctx():
    return main_ctx(anchor=PREDECESSOR, binding=asdict(REVIEWED_CORE_BINDINGS[PREDECESSOR]),
                    provenance=fixture(PREDECESSOR))


def actions(**extra):
    return {**{k: v for k, v in os.environ.items()
               if k not in ("GITHUB_ACTIONS", "CORE_EVIDENCE_CONTEXT", "RUNNER_TEMP")}, **extra}


def git(revision=RUN["GITHUB_SHA"]):
    def command(*args, **_kwargs):
        if args[:2] == ("git", "status"):
            return mock.Mock(returncode=0, stdout=b"")
        if args[:2] == ("git", "rev-parse"):
            return mock.Mock(returncode=0, stdout=revision.encode() + b"\n")
        raise Reached(args)
    return command


def profile(module, group=None):
    capability = created_object.LANES[group][0] if module is created_object else module.CAPABILITY
    return e.read_json(module.MANIFEST)["profiles"][capability]


def profile_union():
    """Every path the contract-read manifest names (the O3 source record's coverage)."""
    return e.read_json(created_object.MANIFEST)["paths"]


def scratch(test):
    (ROOT / ".artifacts").mkdir(exist_ok=True)
    directory = tempfile.TemporaryDirectory(dir=ROOT / ".artifacts")
    test.addCleanup(directory.cleanup)
    return Path(directory.name)


class Verify(unittest.TestCase):
    """(a) verify_context: the anchor's renewal, or a new reviewed anchor over a lower stable release."""

    def refused(self, pattern, value):
        with self.assertRaisesRegex(ValueError, pattern):
            e.verify_context(value, RUN)

    def test_new_anchor_over_the_signed_predecessor_is_admitted(self):
        self.assertEqual(e.verify_context(main_ctx(), RUN)["anchor"], ANCHOR)
        self.assertEqual(e.verify_context(renewal_ctx(), RUN)["predecessor"], PREDECESSOR)

    def test_predecessor_above_the_anchor_or_not_stable_refuses(self):
        for predecessor in ("2026.11.4", "2026.12.0", "2026.11.3b1", "2026.11", "", None, 2026):
            with self.subTest(predecessor=predecessor):
                self.refused("main_predecessor_invalid", main_ctx(predecessor=predecessor))

    def test_unreviewed_anchor_refuses(self):
        for anchor in ("2026.11.2", "2026.11.4", UNREVIEWED):
            with self.subTest(anchor=anchor):
                self.refused("unreviewed binding anchor", main_ctx(anchor=anchor))

    def test_main_provenance_and_binding_cannot_be_substituted(self):
        for key, value in (("source_commit", "d" * 40), ("source_tree", "d" * 40),
                           ("source_archive_sha256", "d" * 64), ("entry_id", "ha-core-2026.11.3-reviewed-v1")):
            changed = main_ctx(); changed["provenance"][key] = value
            with self.subTest(key=key):
                self.refused("main binding provenance mismatch", changed)
        changed = main_ctx(); changed["binding"]["child_consumer"] = "8.5.0"
        self.refused("derived binding changes semantics", changed)
        # The 2026.11.0 fixture under the 2026.11.3 anchor: another release's provenance.
        changed = main_ctx(provenance=fixture(PREDECESSOR))
        self.refused("derived binding changes semantics|main binding provenance mismatch", changed)


class Baseline(unittest.TestCase):
    """(b) authenticated_baseline: the newest signed entry below a new anchor; renewal stays exact."""

    def baseline(self, ctx, entry):
        directory = scratch(self)
        (directory / "predecessor.json").write_bytes(JOURNAL.read_bytes())
        w.write(directory / "baseline.json", entry)
        return proof.authenticated_baseline(ctx, directory)

    def test_newest_signed_predecessor_is_the_baseline(self):
        self.assertEqual(self.baseline(main_ctx(), signed(PREDECESSOR)), signed(PREDECESSOR))

    def test_an_older_signed_entry_is_not_the_newest(self):
        # 2026.10.3 is signed and below 2026.11.3, but 2026.11.0 lies between them.
        with self.assertRaisesRegex(proof.ProofRefusal, "baseline_not_newest"):
            self.baseline(main_ctx(predecessor="2026.10.3"), signed("2026.10.3"))

    def test_an_unsigned_or_altered_baseline_refuses(self):
        for key, value in (("entry_id", "ha-core-2026.11.0-reviewed-v2"), ("source_commit", "d" * 40)):
            with self.subTest(key=key), self.assertRaisesRegex(proof.ProofRefusal, "baseline_not_signed"):
                self.baseline(main_ctx(), {**signed(PREDECESSOR), key: value})

    def test_baseline_version_must_be_the_context_predecessor(self):
        with self.assertRaisesRegex(proof.ProofRefusal, "baseline_version_mismatch"):
            self.baseline(main_ctx(predecessor="2026.10.3"), signed(PREDECESSOR))

    def test_renewal_with_drifted_provenance_still_refuses(self):
        self.assertEqual(self.baseline(renewal_ctx(), signed(PREDECESSOR)), signed(PREDECESSOR))
        for key, value in (("source_commit", "d" * 40), ("image_index_digest", "sha256:" + "d" * 64)):
            ctx = renewal_ctx(); ctx["provenance"][key] = value
            with self.subTest(key=key), self.assertRaisesRegex(proof.ProofRefusal, "baseline_provenance_mismatch"):
                self.baseline(ctx, signed(PREDECESSOR))

    def test_ci_entry_is_the_signed_predecessor_under_the_anchor_s_provenance(self):
        directory = scratch(self)
        (directory / "predecessor.json").write_bytes(JOURNAL.read_bytes())
        w.write(directory / "baseline.json", signed(PREDECESSOR))
        for module in LANES:
            with self.subTest(module=module.__name__), \
                    mock.patch.dict(os.environ, {e.CONTEXT_ENV: str(directory / "context.json")}, clear=True), \
                    mock.patch.object(module, "sha256", return_value=fixture()["source_archive_sha256"]):
                entry = module.LANE_HOST.ci_entry(main_ctx(), directory / "core.tar.gz")
            self.assertEqual(entry, {**signed(PREDECESSOR), **fixture()})


class LaneContext(unittest.TestCase):
    """(c) ci_context admits an anchor only with both the lane's reviewed data and a reviewed binding."""

    def ci(self, module, ctx, environ=None, revision=RUN["GITHUB_SHA"]):
        with mock.patch.dict(os.environ, actions(GITHUB_ACTIONS="true") if environ is None else environ, clear=True), \
                mock.patch.object(lane_host.release, "context", return_value=ctx), \
                mock.patch.object(module, "command", git(revision)):
            return module.LANE_HOST.ci_context()

    def refused(self, module, ctx, environ=None, revision=RUN["GITHUB_SHA"]):
        with self.assertRaises(module.Refusal) as caught:
            self.ci(module, ctx, environ, revision)
        return str(caught.exception)

    def test_every_lane_admits_the_2026_11_3_anchor(self):
        for module in LANES:
            with self.subTest(module=module.__name__):
                self.assertEqual(module.REVIEWED_ANCHORS, frozenset({PREDECESSOR, ANCHOR, NEXT, LATEST, NEWEST, CANDIDATE, CURRENT}))
                self.assertEqual(self.ci(module, main_ctx()), (main_ctx(), RUN["GITHUB_SHA"]))

    def test_an_anchor_without_the_lane_s_reviewed_data_refuses(self):
        for module in LANES:
            with self.subTest(module=module.__name__), \
                    mock.patch.object(module, "REVIEWED_ANCHORS", frozenset({PREDECESSOR})):
                self.assertEqual(self.refused(module, main_ctx()), "lane_anchor_unreviewed")

    def test_lane_data_without_a_reviewed_binding_refuses(self):
        for module in LANES:
            with self.subTest(module=module.__name__), \
                    mock.patch.object(module, "REVIEWED_ANCHORS", frozenset({PREDECESSOR, ANCHOR, UNREVIEWED})):
                self.assertEqual(self.refused(module, main_ctx(anchor=UNREVIEWED)), "lane_anchor_unreviewed")

    def test_off_actions_or_another_commit_still_refuses(self):
        for module in LANES:
            with self.subTest(module=module.__name__):
                self.assertEqual(self.refused(module, main_ctx(), actions()), "ci_mode_requires_actions")
                self.assertEqual(self.refused(module, main_ctx(), revision="9" * 40), "ci_revision_mismatch")

    def test_lane_provenance_is_the_anchor_s_committed_fixture(self):
        self.assertEqual(lane_host.lane_provenance(main_ctx()), fixture())
        # Derived mode: the release inherits the anchor's sources, so its own provenance differs.
        derived = renewal_ctx(); derived.update(mode="derived", provenance={**fixture(PREDECESSOR), "version": "2026.11.1"})
        self.assertEqual(lane_host.lane_provenance(derived), fixture(PREDECESSOR))

    def test_lane_provenance_refuses_drift_or_an_unreviewed_anchor(self):
        for key, value in (("source_commit", "d" * 40), ("source_archive_sha256", "d" * 64),
                           ("version", PREDECESSOR), ("entry_id", "x")):
            ctx = main_ctx(); ctx["provenance"][key] = value
            with self.subTest(key=key), self.assertRaisesRegex(ValueError, "lane_provenance_mismatch"):
                lane_host.lane_provenance(ctx)
        with self.assertRaisesRegex(ValueError, "lane_anchor_unreviewed"):
            lane_host.lane_provenance(main_ctx(anchor="2026.11.2"))

    def test_ci_images_are_the_release_core_and_the_fixture_image(self):
        with mock.patch.object(helper, "command"), mock.patch.object(helper, "cached_image"):
            images = helper.LANE_HOST.ci_images(main_ctx())
        self.assertEqual(images[0], "ghcr.io/home-assistant/home-assistant:2026.11.3@" + fixture()["image_index_digest"])
        self.assertEqual(images[1:], (lane_host.host.FIXTURE_IMAGE,))


class Inputs(unittest.TestCase):
    """(d) Each harness's CI inputs read the anchor's record against the release archive."""

    def build(self, module, group=None, *, record=None, content=lambda path: path.encode()):
        """A synthetic archive of the profile's paths and the anchor record that hashes it."""
        directory = scratch(self)
        commit, paths = fixture()["source_commit"], profile(module, group)
        archive = directory / "core.tar.gz"
        with tarfile.open(archive, "w:gz") as tar:
            for path in paths:
                data = content(path)
                info = tarfile.TarInfo("core-" + commit + "/" + path); info.size = len(data)
                tar.addfile(info, io.BytesIO(data))
        hashes = {path: hashlib.sha256(path.encode()).hexdigest() for path in paths}
        if module is created_object:
            value = {"version": ANCHOR, "commit": commit, "tree": fixture()["source_tree"],
                     "archive_sha256": fixture()["source_archive_sha256"], "hashes": hashes}
        else:
            value = {"core_version": ANCHOR, "source_commit": commit,
                     "source_archive_sha256": fixture()["source_archive_sha256"],
                     "files": [{"path": path, "sha256": hashes[path]} for path in paths]}
        value.update(record or {})
        w.write(directory / "record.json", value)
        return archive, directory / "record.json"

    def cases(self):
        yield from ((module, None) for module in LISTED)
        yield from ((created_object, group) for group in created_object.LANES)

    def source(self, module, group, archive, record, *, anchor=ANCHOR):
        args = (group,) if module is created_object else ()
        with mock.patch.dict(module.ANCHOR_SOURCE_HASHES, {ANCHOR: record}):
            return module.source_manifest(*args, archive, fixture(), release_commit=fixture()["source_commit"],
                                          anchor=anchor)

    def refused(self, module, group, archive, record, code, *, anchor=ANCHOR):
        with self.assertRaises(module.Refusal) as caught:
            self.source(module, group, archive, record, anchor=anchor)
        self.assertEqual(str(caught.exception), PREFIX[module] + "_" + code)

    def test_the_anchor_record_and_release_archive_pass(self):
        for module, group in self.cases():
            with self.subTest(module=module.__name__, group=group):
                archive, record = self.build(module, group)
                self.assertEqual(self.source(module, group, archive, record)["source_hashes_sha256"],
                                 hashlib.sha256(record.read_bytes()).hexdigest())

    def test_a_record_that_is_not_the_anchor_fixture_s_refuses(self):
        for module, group in self.cases():
            keys = (("version", "commit", "archive_sha256", "tree") if module is created_object
                    else ("core_version", "source_commit", "source_archive_sha256"))
            for key in keys:
                value = {"version": PREDECESSOR, "core_version": PREDECESSOR, "tree": "d" * 40}.get(
                    key, "d" * (64 if "sha256" in key else 40))
                with self.subTest(module=module.__name__, group=group, key=key):
                    archive, record = self.build(module, group, record={key: value})
                    self.refused(module, group, archive, record, "source_provenance_mismatch")

    def test_the_2026_11_0_record_under_the_2026_11_3_anchor_refuses(self):
        for module, group in self.cases():
            with self.subTest(module=module.__name__, group=group):
                archive, _ = self.build(module, group)
                self.refused(module, group, archive, module.SOURCE_HASHES, "source_provenance_mismatch")

    def test_a_release_archive_that_differs_from_the_record_refuses(self):
        for module, group in self.cases():
            with self.subTest(module=module.__name__, group=group):
                archive, record = self.build(module, group, content=lambda path: b"drift:" + path.encode())
                self.refused(module, group, archive, record, "source_hash_mismatch")

    def test_an_anchor_without_a_record_refuses(self):
        for module, group in self.cases():
            with self.subTest(module=module.__name__, group=group):
                archive, record = self.build(module, group)
                self.refused(module, group, archive, record, "manifest_missing", anchor="2026.11.2")
                self.refused(module, group, archive, record.with_name("absent.json"), "manifest_missing")

    def test_local_mode_still_reads_only_the_2026_11_0_record(self):
        for module, group in self.cases():
            args = (group,) if module is created_object else ()
            with self.subTest(module=module.__name__, group=group), \
                    mock.patch.object(module, "SOURCE_HASHES", ROOT / ".artifacts/absent.json"), \
                    self.assertRaises(module.Refusal) as caught:
                module.source_manifest(*args, "unused", fixture(PREDECESSOR))
            self.assertEqual(str(caught.exception), PREFIX[module] + "_manifest_missing")

    def test_ci_inputs_pass_the_anchor_and_its_fixture(self):
        archive, commit = Path("core.tar.gz"), fixture()["source_commit"]
        for module, group in self.cases():
            args = (group,) if module is created_object else ()
            with self.subTest(module=module.__name__, group=group), \
                    mock.patch.object(module.LANE_HOST, "ci_entry", return_value="entry"), \
                    mock.patch.object(module, "source_manifest", return_value="sources") as sources, \
                    mock.patch.object(device, "stub_assets", return_value="stubs"):
                module.ci_inputs(*args, main_ctx(), archive)
            sources.assert_called_once_with(*args, archive, fixture(), release_commit=commit, anchor=ANCHOR)

    def test_ci_inputs_refuse_a_context_whose_provenance_is_not_the_fixture(self):
        ctx = main_ctx(); ctx["provenance"]["source_archive_sha256"] = "d" * 64
        for module, group in self.cases():
            args = (group,) if module is created_object else ()
            with self.subTest(module=module.__name__, group=group), \
                    mock.patch.object(module.LANE_HOST, "ci_entry", return_value="entry"), \
                    mock.patch.object(module, "source_manifest", side_effect=Reached), \
                    mock.patch.object(device, "stub_assets", return_value="stubs"), \
                    self.assertRaisesRegex(ValueError, "lane_provenance_mismatch"):
                module.ci_inputs(*args, ctx, Path("core.tar.gz"))

    def test_device_and_helper_lanes_list_the_reviewed_anchors(self):
        for module in (device, helper):
            with self.subTest(module=module.__name__):
                self.assertEqual(module.REVIEWED_ANCHORS, frozenset({PREDECESSOR, ANCHOR, NEXT, LATEST, NEWEST, CANDIDATE, CURRENT}))

    def test_a2_matter_identifier_is_reviewed_for_the_anchor(self):
        devices = [{"id": "dev-1", "identifiers": [["matter", "deviceid_" + "0" * 16 + "-" + "00000000000000A1"
                                                     + "-MatterNodeDevice"]]}]
        self.assertEqual(a2_acceptance.registry_node_devices(devices, anchor=ANCHOR),
                         a2_acceptance.registry_node_devices(devices, anchor=PREDECESSOR))
        self.assertEqual(a2_acceptance.node_identifier(ANCHOR).pattern, a2_acceptance.node_identifier(PREDECESSOR).pattern)
        for anchor in ("2026.11.2", "2026.11.4", None):
            with self.subTest(anchor=anchor), self.assertRaisesRegex(ValueError, "lane_anchor_unreviewed"):
                a2_acceptance.node_identifier(anchor)


class CommittedRecords(unittest.TestCase):
    """(g) The four new records are the anchor fixture's exact archive, on the manifest profile."""

    def test_records_are_bound_to_the_anchor_fixture(self):
        for module, (path, digest, differing) in RECORDS.items():
            with self.subTest(module=module.__name__):
                self.assertEqual(module.ANCHOR_SOURCE_HASHES,
                                 {ANCHOR: ROOT / path, NEXT: ROOT / RECORDS_NEXT[module][0],
                                  LATEST: ROOT / RECORDS_LATEST[module][0], NEWEST: ROOT / RECORDS_NEWEST[module][0],
                                  CANDIDATE: ROOT / RECORDS_CANDIDATE[module][0],
                                  CURRENT: ROOT / RECORDS_CURRENT[module][0]})
                self.assertEqual(hashlib.sha256((ROOT / path).read_bytes()).hexdigest(), digest)
                record = e.read_json(ROOT / path)
                self.assertEqual((record["core_version"], record["source_commit"], record["source_archive_sha256"]),
                                 (ANCHOR, fixture()["source_commit"], fixture()["source_archive_sha256"]))
                self.assertEqual([row["path"] for row in record["files"]], profile(module))
                old = {row["path"]: row["sha256"] for row in e.read_json(module.SOURCE_HASHES)["files"]}
                self.assertEqual({row["path"] for row in record["files"] if old[row["path"]] != row["sha256"]}, differing)

    def test_created_object_reads_the_o3_source_record(self):
        record = e.read_json(CORE_SOURCES / "2026.11.3.json")
        self.assertEqual(created_object.ANCHOR_SOURCE_HASHES,
                         {ANCHOR: CORE_SOURCES / "2026.11.3.json", NEXT: CORE_SOURCES / "2026.12.0.json",
                          LATEST: CORE_SOURCES / "2026.12.1.json", NEWEST: CORE_SOURCES / "2026.12.2.json",
                          CANDIDATE: CORE_SOURCES / "2026.12.3.json", CURRENT: CORE_SOURCES / "2026.12.4.json"})
        self.assertEqual((record["version"], record["commit"], record["tree"], record["archive_sha256"]),
                         (ANCHOR, fixture()["source_commit"], fixture()["source_tree"], fixture()["source_archive_sha256"]))
        for group in created_object.LANES:
            self.assertLessEqual(set(profile(created_object, group)), set(record["hashes"]))

    def test_fixture_is_the_reviewed_binding_s(self):
        self.assertEqual(fixture()["image_index_digest"], REVIEWED_CORE_BINDINGS[ANCHOR].image_index_digest)
        self.assertEqual(fixture()["version"], ANCHOR)

    @unittest.skipUnless(REAL_ARCHIVE.is_file(), "the exact 2026.11.3 archive is local scratch only")
    def test_the_exact_archive_matches_every_record(self):
        self.assertEqual(hashlib.sha256(REAL_ARCHIVE.read_bytes()).hexdigest(), fixture()["source_archive_sha256"])
        commit = fixture()["source_commit"]
        for module in LISTED:
            with self.subTest(module=module.__name__):
                self.assertEqual(module.source_manifest(REAL_ARCHIVE, fixture(), release_commit=commit, anchor=ANCHOR)[
                    "profile_paths"], len(profile(module)))
        for group in created_object.LANES:
            with self.subTest(group=group):
                self.assertEqual(created_object.source_manifest(group, REAL_ARCHIVE, fixture(), release_commit=commit,
                                                                anchor=ANCHOR)["profile_paths"],
                                 len(profile(created_object, group)))


class Prepare(unittest.TestCase):
    """(e) prepare: a reviewed binding is its own main anchor; any disagreement refuses, never derived."""

    def run_prepare(self, version=ANCHOR, *, after=None, image=None):
        directory = scratch(self) / "prepared"
        self.assertEqual(max(signed_versions(at_sequence_18(JOURNAL.read_bytes())[0]), key=e.version_key), PREDECESSOR)
        before = e.read_json(CORE_SOURCES / "2026.11.0.json"); before["tag_commit"] = before["commit"]
        after = e.read_json(CORE_SOURCES / "2026.11.3.json") if after is None else after
        tag = {"tag_name": version, "published_at": "2026-11-20T00:00:00Z"}
        def api(endpoint, **_kwargs):
            if endpoint == "repos/home-assistant/core/releases/tags/" + version:
                return tag
            if "/git/ref/heads/" in endpoint:
                return None
            if "/workflows/" in endpoint:
                return {"workflow_runs": []}
            raise AssertionError(endpoint)
        if image is None:
            image = (fixture()["image_index_digest"], fixture()["architecture_manifests"], {"oci": "receipts"})
        provenance = mock.Mock(side_effect=image) if isinstance(image, BaseException) else mock.Mock(return_value=image)
        env = {**RUN, "GITHUB_REF": "refs/heads/main", "GITHUB_REPOSITORY": w.REPOSITORY,
               "GITHUB_EVENT_NAME": "workflow_dispatch", "GITHUB_OUTPUT": str(directory.parent / "outputs"),
               "GITHUB_STEP_SUMMARY": str(directory.parent / "summary")}
        with mock.patch.dict(os.environ, env, clear=True), \
                mock.patch.object(w, "registry_input", return_value=(JOURNAL.read_bytes(), True)), \
                mock.patch.object(w, "journal", side_effect=at_sequence_18), \
                mock.patch.object(w, "github", side_effect=api), \
                mock.patch.object(w, "source", side_effect=[before, after]) as source, \
                mock.patch.object(w, "image_provenance", provenance):
            self.last = directory
            w.prepare(directory, False, version)
        self.assertEqual([c.args[0] for c in source.call_args_list], [PREDECESSOR, version])
        return directory, provenance

    def outputs(self, directory):
        return dict(line.split("=", 1) for line in (directory.parent / "outputs").read_text().splitlines())

    def test_2026_11_3_is_a_main_context_over_the_signed_2026_11_0(self):
        directory, provenance = self.run_prepare()
        provenance.assert_called_once_with(ANCHOR, fixture()["source_commit"])
        ctx = e.read_json(directory / "release.json")
        self.assertEqual((ctx["mode"], ctx["anchor"], ctx["predecessor"], ctx["fixture"], ctx["proof"]),
                         ("main", ANCHOR, PREDECESSOR, False, None))
        self.assertEqual(ctx["provenance"], fixture())
        self.assertEqual(ctx["binding"], asdict(REVIEWED_CORE_BINDINGS[ANCHOR]))
        self.assertEqual(e.read_json(directory / "baseline.json"), signed(PREDECESSOR))
        self.assertEqual(e.read_json(directory / "state.json"),
                         {"registry_exists": True, "acceptance": False, "withhold": []})
        self.assertEqual(e.read_json(directory / "oci.json"), {"oci": "receipts"})
        # O3 is disclosure only: the sources differ, and the reviewed binding still runs.
        self.assertFalse(e.read_json(directory / "comparison.json")["inherited"])
        out = self.outputs(directory)
        self.assertEqual((out["refused"], out["run"], out["release"], out["registry_exists"]), ("false", "true", ANCHOR, "true"))
        self.assertEqual([row["ha_version"] for row in json.loads(out["matrix"])["include"]], [ANCHOR])
        self.assertEqual(e.verify_context(ctx, RUN), ctx)

    def test_a_reviewed_fixture_that_disagrees_with_the_source_or_image_refuses(self):
        cases = [("commit", {"commit": "d" * 40, "tag_commit": "d" * 40}, None), ("tree", {"tree": "d" * 40}, None),
                 ("archive", {"archive_sha256": "d" * 64}, None)]
        index, platforms = fixture()["image_index_digest"], fixture()["architecture_manifests"]
        cases += [("index", {}, ("sha256:" + "d" * 64, platforms, {})),
                  ("platforms", {}, (index, {**platforms, "linux/arm64": "sha256:" + "d" * 64}, {})),
                  ("platform set", {}, (index, {"linux/amd64": platforms["linux/amd64"]}, {}))]
        for name, change, image in cases:
            after = {**e.read_json(CORE_SOURCES / "2026.11.3.json"), **change}
            with self.subTest(name=name):
                with self.assertRaisesRegex(ValueError, "reviewed_binding_mismatch"):
                    self.run_prepare(after=after, image=image)
                # Refused before any context, baseline, state, receipt or step output exists.
                for written in ("release.json", "baseline.json", "state.json", "oci.json"):
                    self.assertFalse((self.last / written).exists(), written)
                self.assertFalse((self.last.parent / "outputs").exists())

    def test_a_fixture_for_another_version_refuses(self):
        # The O3 record check already pins the fixture file to its version; this is prepare's own copy.
        real, name = w.read_json, core_lane_bindings.provenance_name(ANCHOR)
        def read(path):
            value = real(path)
            return {**value, "version": PREDECESSOR} if Path(path).name == name else value
        with mock.patch.object(w, "read_json", side_effect=read), \
                self.assertRaisesRegex(ValueError, "reviewed_binding_mismatch"):
            self.run_prepare()
        self.assertFalse((self.last / "release.json").exists())

    def test_at_the_committed_tip_2026_11_3_is_published_and_prepare_runs_nothing(self):
        # HAMCP-462/HAMCP-549: the committed journal itself, unmasked, signs 2026.11.3.
        self.assertEqual(max(signed_versions(w.journal(JOURNAL.read_bytes())[0]), key=e.version_key), ANCHOR)
        directory = scratch(self) / "prepared"
        tag = {"tag_name": ANCHOR, "published_at": "2026-11-20T00:00:00Z"}
        def api(endpoint, **_kwargs):
            if endpoint == "repos/home-assistant/core/releases/tags/" + ANCHOR:
                return tag
            raise AssertionError(endpoint)
        env = {**RUN, "GITHUB_REF": "refs/heads/main", "GITHUB_REPOSITORY": w.REPOSITORY,
               "GITHUB_EVENT_NAME": "workflow_dispatch", "GITHUB_OUTPUT": str(directory.parent / "outputs"),
               "GITHUB_STEP_SUMMARY": str(directory.parent / "summary")}
        with mock.patch.dict(os.environ, env, clear=True), \
                mock.patch.object(w, "registry_input", return_value=(JOURNAL.read_bytes(), True)), \
                mock.patch.object(w, "github", side_effect=api), \
                mock.patch.object(w, "source", side_effect=Reached("source")), \
                mock.patch.object(w, "image_provenance", side_effect=Reached("image_provenance")):
            w.prepare(directory, False, ANCHOR)
        self.assertFalse((directory / "release.json").exists())
        out = self.outputs(directory)
        self.assertEqual((out["refused"], out["run"], out["release"]), ("false", "false", "none"))

    def test_an_unreviewed_version_still_takes_the_o3_refusal(self):
        after = {**e.read_json(CORE_SOURCES / "2026.11.3.json"), "version": "2026.11.99"}
        directory, provenance = self.run_prepare("2026.11.99", after=after, image=Reached("image_provenance"))
        provenance.assert_not_called()
        self.assertFalse((directory / "release.json").exists())
        out = self.outputs(directory)
        self.assertEqual((out["refused"], out["run"], out["release"]), ("true", "false", "2026.11.99"))

    def refused_for(self, *modules):
        """Run prepare with ``modules`` not listing the anchor; every refusal must be total."""
        with contextlib.ExitStack() as stack:
            for module in modules:
                stack.enter_context(mock.patch.object(module, "REVIEWED_ANCHORS", frozenset({PREDECESSOR})))
            directory, provenance = self.run_prepare(image=Reached("image_provenance"))
        provenance.assert_not_called()
        out = self.outputs(directory)
        self.assertEqual((out["refused"], out["run"], out["release"], out["matrix"], out["groups"]),
                         ("true", "false", ANCHOR, '{"include":[]}', '{"include":[]}'))
        for name in ("release.json", "oci.json", "baseline.json", "state.json", "coverage.json"):
            self.assertFalse((directory / name).exists(), name)
        self.assertEqual(e.read_json(directory / "refusal.json"),
                         {"reason": "reviewed_binding_lane_anchor_missing",
                          "lanes": sorted(module.__name__ for module in modules)})
        return directory

    def test_a_binding_every_lane_lists_runs(self):
        self.assertEqual(w.lanes_missing_anchor(ANCHOR), [])
        self.assertEqual(self.outputs(self.run_prepare()[0])["run"], "true")

    def test_a_binding_any_one_lane_omits_refuses_before_any_matrix_or_handoff(self):
        for module in LANES:
            with self.subTest(module=module.__name__):
                self.refused_for(module)

    def test_a_binding_several_lanes_omit_names_every_one(self):
        self.refused_for(*LANES)
        self.refused_for(helper, created_object)

    def test_the_refusal_job_reports_the_lane_reason_not_an_o3_proof(self):
        directory = self.refused_for(security)
        with self.assertRaises(SystemExit) as caught:
            w.fail_refusal(directory)
        self.assertEqual(str(caught.exception), "reviewed_binding_lane_anchor_missing: core_security_metadata_local")
        (directory / "refusal.json").unlink()
        with self.assertRaises(SystemExit) as caught:
            w.fail_refusal(directory)
        self.assertTrue(str(caught.exception).startswith("binding PR required: "))

    def assert_guarded_lane_list(self):
        import core_evidence_lane_group as group
        harnesses = {module for pairs in group.HARNESSES.values() for module, _ in pairs}
        self.assertEqual(set(w.LANE_ANCHOR_MODULES), {m.__name__ for m in harnesses if hasattr(m, "REVIEWED_ANCHORS")})
        self.assertEqual(set(w.LANE_ANCHOR_MODULES), {m.__name__ for m in LANES})
        # A2 has no list of its own: its CI context is A1's. HAMCP-778, architect ruling 2026-12-17
        # (R1 option A): neither has the radio stub lane, the thread group's third process.
        self.assertEqual({m.__name__ for m in harnesses} - set(w.LANE_ANCHOR_MODULES), NO_ANCHOR_LIST)

    def test_the_guarded_lane_list_is_every_harness_with_an_anchor_list(self):
        self.assert_guarded_lane_list()

    def test_a_fourth_harness_without_an_anchor_list_is_refused(self):
        # HAMCP-778 ruling: admitting the radio lane admits no other harness without a list.
        import core_evidence_lane_group as group
        fourth = types.ModuleType("core_unnamed_lane_local")
        thread = (*group.HARNESSES["thread_matter_topology"], (fourth, ("CORE",)))
        with mock.patch.dict(group.HARNESSES, {"thread_matter_topology": thread}), \
                self.assertRaises(AssertionError):
            self.assert_guarded_lane_list()


def assembly(test, value, state, baseline=PREDECESSOR, base=None, predecessor=SEQUENCE_19):
    """D8's producer layout for one main context, every group passing."""
    base = scratch(test) if base is None else base
    prepared = base / "prepared"; receipts = base / "receipts"; prepared.mkdir(); receipts.mkdir()
    (prepared / "predecessor.json").write_bytes(predecessor.read_bytes())
    w.write(prepared / "baseline.json", signed(baseline))
    w.write(prepared / "state.json", state)
    context_path = base / "context.json"; context_path.write_bytes(e.canonical(value)); sha = e.digest(context_path.read_bytes())
    w.write(receipts / "cleanup.json", {"clean": True, "run": RUN, "context_sha256": sha})
    for name, ids in e.groups().items():
        receipt = {"model": "core-evidence-group-v1", "group": name, "passed": True, "run": RUN,
                   "release": value["provenance"]["version"], "context_sha256": sha, "profiles": ids}
        if name in e.LANE_GROUPS:
            folder = receipts / w.producer_name("release", name); folder.mkdir()
            w.write(folder / (name + ".json"), receipt)
            w.write(folder / ("cleanup-" + name + ".json"), {
                "clean": True, "run": RUN, "context_sha256": sha, "group": name,
                "owned": {"containers": ["hamcp-lane-" + name + "-core"], "networks": ["hamcp-lane-" + name]}})
        else:
            w.write(receipts / (name + ".json"), receipt)
    env = {**RUN, e.CONTEXT_ENV: str(context_path), "CORE_EVIDENCE_CONTEXT_SHA256": sha, "GITHUB_OUTPUT": str(base / "out")}
    with mock.patch.dict(os.environ, env, clear=True):
        w.assemble(prepared, receipts, "release")
    return receipts / "candidate"


class Assemble(unittest.TestCase):
    """(f) The new anchor's entry carries a reviewed name; a renewal keeps its own."""

    PRODUCTION = {"acceptance": False, "registry_exists": True, "withhold": []}

    def test_the_new_anchor_entry_is_ha_core_2026_11_3_reviewed_v1(self):
        candidate = assembly(self, main_ctx(), self.PRODUCTION)
        entry = e.read_json(candidate / "entry.json")
        self.assertEqual(entry["entry_id"], "ha-core-2026.11.3-reviewed-v1")
        self.assertNotEqual(entry["entry_id"], fixture()["entry_id"])
        self.assertEqual({k: entry[k] for k in fixture() if k != "entry_id"},
                         {k: v for k, v in fixture().items() if k != "entry_id"})
        self.assertEqual(entry["capabilities"], signed(PREDECESSOR)["capabilities"])
        # The unchanged add appends it; the signed 2026.11.0 entry is carried byte-identical.
        envelope = e.read_json(candidate / "core-candidate.json")["envelope"]
        target = next(x for x in envelope["entries"] if x["version"] == ANCHOR)
        self.assertEqual(target["entry_id"], "ha-core-2026.11.3-reviewed-v1")
        self.assertEqual(e.canonical(next(x for x in envelope["entries"] if x["version"] == PREDECESSOR)),
                         e.canonical(signed(PREDECESSOR)))

    def test_the_sequence_19_fixture_is_the_exact_prefix_of_the_committed_tip(self):
        raw = SEQUENCE_19.read_bytes()
        self.assertEqual(hashlib.sha256(raw).hexdigest(),
                         "d30648e42eec2ea8e2306ebc17971f3ec766ff1f5de82db5e90653fb97b06fb1")
        old, tip = REAL_JOURNAL(raw)[0], REAL_JOURNAL(JOURNAL.read_bytes())[0]
        self.assertEqual((old.accepted.sequence, tip.accepted.sequence), (19, 20))
        self.assertEqual(json.loads(JOURNAL.read_bytes())["envelopes"][:19], json.loads(raw)["envelopes"])

    def test_over_the_sequence_20_tip_the_38_reference_add_refuses(self):
        # Sequence 20 holds 39 references for 2026.11.3; the unchanged add never drops one.
        base = scratch(self)
        with self.assertRaises(subprocess.CalledProcessError):
            assembly(self, main_ctx(), self.PRODUCTION, base=base, predecessor=JOURNAL)
        self.assertFalse((base / "receipts/candidate/core-candidate.json").exists())

    def test_a_renewal_keeps_its_entry_id(self):
        candidate = assembly(self, renewal_ctx(), {**self.PRODUCTION, "acceptance": True})
        self.assertEqual(e.read_json(candidate / "entry.json")["entry_id"], signed(PREDECESSOR)["entry_id"])
        # Without acceptance a renewal keeps the pre-HAMCP-489 behaviour: the context's own entry_id,
        # which the unchanged add refuses as a changed release identity.
        base = scratch(self)
        with self.assertRaises(subprocess.CalledProcessError):
            assembly(self, renewal_ctx(), self.PRODUCTION, base=base)
        entry = e.read_json(base / "receipts/candidate/entry.json")
        self.assertEqual(entry["entry_id"], fixture(PREDECESSOR)["entry_id"])


class Candidate_2026_12_0(unittest.TestCase):
    """HAMCP-653: Core 2026.12.0 as a reviewed main anchor over the signed 2026.11.3 (HAMCP-489 pattern)."""

    SIGNED = ANCHOR

    @staticmethod
    def ctx(**changes):
        value = main_ctx(anchor=NEXT, binding=asdict(REVIEWED_CORE_BINDINGS[NEXT]), provenance=fixture(NEXT),
                         predecessor=ANCHOR)
        value.update(changes)
        return value

    def test_prepare_s_lane_guard_lists_no_lane_missing_the_candidate(self):
        # HAMCP-636 R1: this pull request lifts prepare()'s reviewed_binding_lane_anchor_missing refusal for 2026.12.0.
        self.assertEqual(w.lanes_missing_anchor(NEXT), [])
        for module in LANES:
            with self.subTest(module=module.__name__), \
                    mock.patch.object(module, "REVIEWED_ANCHORS", module.REVIEWED_ANCHORS - {NEXT}):
                self.assertEqual(w.lanes_missing_anchor(NEXT), [module.__name__])

    def test_the_candidate_is_admitted_over_the_signed_2026_11_3(self):
        self.assertEqual(e.verify_context(self.ctx(), RUN)["anchor"], NEXT)
        self.assertEqual(e.verify_context(self.ctx(), RUN)["predecessor"], ANCHOR)
        for predecessor in ("2026.12.1", "2026.12.0b1", "2026.12", ""):
            with self.subTest(predecessor=predecessor), self.assertRaisesRegex(ValueError, "main_predecessor_invalid"):
                e.verify_context(self.ctx(predecessor=predecessor), RUN)

    def test_the_candidate_provenance_and_binding_cannot_be_substituted(self):
        for key, value in (("source_commit", "d" * 40), ("source_tree", "d" * 40),
                           ("source_archive_sha256", "d" * 64)):
            changed = self.ctx(); changed["provenance"][key] = value
            with self.subTest(key=key), self.assertRaisesRegex(ValueError, "main binding provenance mismatch"):
                e.verify_context(changed, RUN)
        # The 2026.11.3 fixture under the 2026.12.0 anchor: another release's provenance.
        with self.assertRaisesRegex(ValueError, "derived binding changes semantics|main binding provenance mismatch"):
            e.verify_context(self.ctx(provenance=fixture(ANCHOR)), RUN)

    def test_every_lane_admits_the_candidate_and_refuses_it_without_reviewed_data(self):
        for module in LANES:
            with self.subTest(module=module.__name__):
                self.assertIn(NEXT, module.REVIEWED_ANCHORS)
                self.assertEqual(LaneContext.ci(self, module, self.ctx()), (self.ctx(), RUN["GITHUB_SHA"]))
                with mock.patch.object(module, "REVIEWED_ANCHORS", frozenset({PREDECESSOR, ANCHOR})), \
                        self.assertRaises(module.Refusal) as caught:
                    LaneContext.ci(self, module, self.ctx())
                self.assertEqual(str(caught.exception), "lane_anchor_unreviewed")

    def test_lane_provenance_is_the_candidate_s_committed_fixture(self):
        self.assertEqual(lane_host.lane_provenance(self.ctx()), fixture(NEXT))
        for key, value in (("source_commit", "d" * 40), ("version", ANCHOR), ("entry_id", "x")):
            changed = self.ctx(); changed["provenance"][key] = value
            with self.subTest(key=key), self.assertRaisesRegex(ValueError, "lane_provenance_mismatch"):
                lane_host.lane_provenance(changed)

    def test_records_are_bound_to_the_candidate_fixture(self):
        for module, (path, digest, changed) in RECORDS_NEXT.items():
            with self.subTest(module=module.__name__):
                self.assertEqual(hashlib.sha256((ROOT / path).read_bytes()).hexdigest(), digest)
                record = e.read_json(ROOT / path)
                self.assertEqual((record["core_version"], record["source_commit"], record["source_archive_sha256"]),
                                 (NEXT, fixture(NEXT)["source_commit"], fixture(NEXT)["source_archive_sha256"]))
                self.assertEqual([row["path"] for row in record["files"]], profile(module))
                old = {row["path"]: row["sha256"] for row in e.read_json(ROOT / RECORDS[module][0])["files"]}
                differing = {row["path"] for row in record["files"] if old[row["path"]] != row["sha256"]}
                self.assertEqual(len(differing), changed)
                self.assertIn("homeassistant/const.py" if module is not security else "homeassistant/core_config.py",
                              differing)

    def test_created_object_reads_the_candidate_o3_record(self):
        record = e.read_json(CORE_SOURCES / "2026.12.0.json")
        self.assertEqual((record["version"], record["commit"], record["tree"], record["archive_sha256"]),
                         (NEXT, fixture(NEXT)["source_commit"], fixture(NEXT)["source_tree"],
                          fixture(NEXT)["source_archive_sha256"]))
        for group in created_object.LANES:
            self.assertLessEqual(set(profile(created_object, group)), set(record["hashes"]))

    def test_a_record_that_is_not_the_candidate_fixture_s_refuses(self):
        for module in LISTED:
            record = e.read_json(ROOT / RECORDS_NEXT[module][0])
            for key in ("core_version", "source_commit", "source_archive_sha256"):
                with self.subTest(module=module.__name__, key=key):
                    drifted = {**record, key: ANCHOR if key == "core_version" else "d" * (64 if "sha" in key else 40)}
                    directory = scratch(self); path = directory / "record.json"; w.write(path, drifted)
                    with mock.patch.dict(module.ANCHOR_SOURCE_HASHES, {NEXT: path}), \
                            self.assertRaises(module.Refusal) as caught:
                        module.source_manifest(directory / "absent.tar.gz", fixture(NEXT),
                                               release_commit=fixture(NEXT)["source_commit"], anchor=NEXT)
                    self.assertEqual(str(caught.exception), PREFIX[module] + "_source_provenance_mismatch")

    def test_the_2026_11_3_record_under_the_candidate_refuses(self):
        for module in LISTED:
            with self.subTest(module=module.__name__), \
                    mock.patch.dict(module.ANCHOR_SOURCE_HASHES, {NEXT: ROOT / RECORDS[module][0]}), \
                    self.assertRaises(module.Refusal) as caught:
                module.source_manifest(Path("absent.tar.gz"), fixture(NEXT),
                                       release_commit=fixture(NEXT)["source_commit"], anchor=NEXT)
            self.assertEqual(str(caught.exception), PREFIX[module] + "_source_provenance_mismatch")

    def test_the_a2_matter_identifier_is_reviewed_for_the_candidate(self):
        devices = [{"id": "dev-1", "identifiers": [["matter", "deviceid_" + "0" * 16 + "-" + "00000000000000A1"
                                                     + "-MatterNodeDevice"]]}]
        self.assertEqual(a2_acceptance.registry_node_devices(devices, anchor=NEXT),
                         a2_acceptance.registry_node_devices(devices, anchor=ANCHOR))
        self.assertEqual(a2_acceptance.node_identifier(NEXT).pattern, a2_acceptance.node_identifier(ANCHOR).pattern)
        for anchor in (UNREVIEWED, "2026.11.4", None):
            with self.subTest(anchor=anchor), self.assertRaisesRegex(ValueError, "lane_anchor_unreviewed"):
                a2_acceptance.node_identifier(anchor)

    def test_the_candidate_is_not_signed_so_the_signed_baseline_is_2026_11_3(self):
        self.assertNotIn(NEXT, signed_versions(w.journal(JOURNAL.read_bytes())[0]))
        self.assertEqual(signed(ANCHOR)["version"], ANCHOR)
        self.assertEqual(Baseline.baseline(self, self.ctx(), signed(ANCHOR)), signed(ANCHOR))
        with self.assertRaisesRegex(proof.ProofRefusal, "baseline_not_newest"):
            Baseline.baseline(self, self.ctx(predecessor=PREDECESSOR), signed(PREDECESSOR))


class Reviewed_2026_12_1(unittest.TestCase):
    """HAMCP-663: Core 2026.12.1 as a reviewed main anchor, the production Core after 2026.12.0.

    Per-Core owner signing is retired for CI (Josh D17), so the reviewed binding, the lane fixture, the
    lane records and the O3 source record are the whole of its admission; the signed baseline stays 2026.11.3.
    """

    @staticmethod
    def ctx(**changes):
        value = main_ctx(anchor=LATEST, binding=asdict(REVIEWED_CORE_BINDINGS[LATEST]), provenance=fixture(LATEST),
                         predecessor=ANCHOR)
        value.update(changes)
        return value

    def test_the_binding_keeps_the_2026_12_0_semantics_with_its_own_digest(self):
        latest, previous = REVIEWED_CORE_BINDINGS[LATEST], REVIEWED_CORE_BINDINGS[NEXT]
        self.assertEqual(replace(latest, image_index_digest=previous.image_index_digest), previous)
        self.assertEqual(latest.image_index_digest, fixture(LATEST)["image_index_digest"])
        self.assertNotEqual(latest.image_index_digest, previous.image_index_digest)

    def test_prepare_s_lane_guard_lists_no_lane_missing_it(self):
        self.assertEqual(w.lanes_missing_anchor(LATEST), [])
        for module in LANES:
            with self.subTest(module=module.__name__), \
                    mock.patch.object(module, "REVIEWED_ANCHORS", module.REVIEWED_ANCHORS - {LATEST}):
                self.assertEqual(w.lanes_missing_anchor(LATEST), [module.__name__])

    def test_it_is_admitted_over_the_signed_2026_11_3_and_not_over_a_lower_or_unstable_predecessor(self):
        self.assertEqual(e.verify_context(self.ctx(), RUN)["anchor"], LATEST)
        self.assertEqual(e.verify_context(self.ctx(), RUN)["predecessor"], ANCHOR)
        for predecessor in (UNREVIEWED, "2026.12.1b1", "2026.12", ""):
            with self.subTest(predecessor=predecessor), self.assertRaisesRegex(ValueError, "main_predecessor_invalid"):
                e.verify_context(self.ctx(predecessor=predecessor), RUN)

    def test_provenance_and_binding_cannot_be_substituted(self):
        for key, value in (("source_commit", "d" * 40), ("source_tree", "d" * 40), ("source_archive_sha256", "d" * 64)):
            changed = self.ctx(); changed["provenance"][key] = value
            with self.subTest(key=key), self.assertRaisesRegex(ValueError, "main binding provenance mismatch"):
                e.verify_context(changed, RUN)
        # The 2026.12.0 fixture under the 2026.12.1 anchor: another release's provenance.
        with self.assertRaisesRegex(ValueError, "derived binding changes semantics|main binding provenance mismatch"):
            e.verify_context(self.ctx(provenance=fixture(NEXT)), RUN)

    def test_every_lane_admits_it_and_refuses_it_without_reviewed_data(self):
        for module in LANES:
            with self.subTest(module=module.__name__):
                self.assertIn(LATEST, module.REVIEWED_ANCHORS)
                self.assertEqual(LaneContext.ci(self, module, self.ctx()), (self.ctx(), RUN["GITHUB_SHA"]))
                with mock.patch.object(module, "REVIEWED_ANCHORS", frozenset({PREDECESSOR, ANCHOR, NEXT})), \
                        self.assertRaises(module.Refusal) as caught:
                    LaneContext.ci(self, module, self.ctx())
                self.assertEqual(str(caught.exception), "lane_anchor_unreviewed")

    def test_lane_provenance_is_its_committed_fixture(self):
        self.assertEqual(lane_host.lane_provenance(self.ctx()), fixture(LATEST))
        for key, value in (("source_commit", "d" * 40), ("version", NEXT), ("entry_id", "x")):
            changed = self.ctx(); changed["provenance"][key] = value
            with self.subTest(key=key), self.assertRaisesRegex(ValueError, "lane_provenance_mismatch"):
                lane_host.lane_provenance(changed)

    def test_records_are_bound_to_its_fixture_and_differ_from_2026_12_0_in_exactly_the_reviewed_files(self):
        # HAMCP-663 O3: const.py (PATCH_VERSION) and helpers/json.py (circular-reference reporting) are the
        # only contract-read files that moved; the reviewed set is pinned so another change refuses review.
        for module, (path, digest, differing) in RECORDS_LATEST.items():
            with self.subTest(module=module.__name__):
                self.assertEqual(hashlib.sha256((ROOT / path).read_bytes()).hexdigest(), digest)
                record = e.read_json(ROOT / path)
                self.assertEqual((record["core_version"], record["source_commit"], record["source_archive_sha256"]),
                                 (LATEST, fixture(LATEST)["source_commit"], fixture(LATEST)["source_archive_sha256"]))
                self.assertEqual([row["path"] for row in record["files"]], profile(module))
                old = {row["path"]: row["sha256"] for row in e.read_json(ROOT / RECORDS_NEXT[module][0])["files"]}
                self.assertEqual({row["path"] for row in record["files"] if old[row["path"]] != row["sha256"]}, differing)

    def test_created_object_reads_its_o3_record(self):
        record = e.read_json(CORE_SOURCES / "2026.12.1.json")
        self.assertEqual((record["version"], record["commit"], record["tree"], record["archive_sha256"]),
                         (LATEST, fixture(LATEST)["source_commit"], fixture(LATEST)["source_tree"],
                          fixture(LATEST)["source_archive_sha256"]))
        for group in created_object.LANES:
            self.assertLessEqual(set(profile(created_object, group)), set(record["hashes"]))
        # The committed 2026.12.0 and 2026.12.1 O3 records differ in the four reviewed contract-read files,
        # and (HAMCP-770, inventoried after that review) in matter/binary_sensor.py.
        before = e.read_json(CORE_SOURCES / "2026.12.0.json")["hashes"]
        self.assertEqual(set(before), set(record["hashes"]))
        moved = {path for path in profile_union() if path in before and before[path] != record["hashes"][path]}
        self.assertEqual(moved, {"homeassistant/components/light/services.yaml",
                                 "homeassistant/components/template/cover.py",
                                 "homeassistant/const.py", "homeassistant/helpers/json.py",
                                 "homeassistant/components/matter/binary_sensor.py"})

    def test_a_record_that_is_not_its_fixture_s_refuses(self):
        for module in LISTED:
            record = e.read_json(ROOT / RECORDS_LATEST[module][0])
            for key in ("core_version", "source_commit", "source_archive_sha256"):
                with self.subTest(module=module.__name__, key=key):
                    drifted = {**record, key: NEXT if key == "core_version" else "d" * (64 if "sha" in key else 40)}
                    directory = scratch(self); path = directory / "record.json"; w.write(path, drifted)
                    with mock.patch.dict(module.ANCHOR_SOURCE_HASHES, {LATEST: path}), \
                            self.assertRaises(module.Refusal) as caught:
                        module.source_manifest(directory / "absent.tar.gz", fixture(LATEST),
                                               release_commit=fixture(LATEST)["source_commit"], anchor=LATEST)
                    self.assertEqual(str(caught.exception), PREFIX[module] + "_source_provenance_mismatch")

    def test_the_2026_12_0_record_under_it_refuses(self):
        for module in LISTED:
            with self.subTest(module=module.__name__), \
                    mock.patch.dict(module.ANCHOR_SOURCE_HASHES, {LATEST: ROOT / RECORDS_NEXT[module][0]}), \
                    self.assertRaises(module.Refusal) as caught:
                module.source_manifest(Path("absent.tar.gz"), fixture(LATEST),
                                       release_commit=fixture(LATEST)["source_commit"], anchor=LATEST)
            self.assertEqual(str(caught.exception), PREFIX[module] + "_source_provenance_mismatch")

    def test_the_a2_matter_identifier_is_reviewed_for_it(self):
        devices = [{"id": "dev-1", "identifiers": [["matter", "deviceid_" + "0" * 16 + "-" + "00000000000000A1"
                                                     + "-MatterNodeDevice"]]}]
        self.assertEqual(a2_acceptance.registry_node_devices(devices, anchor=LATEST),
                         a2_acceptance.registry_node_devices(devices, anchor=NEXT))
        self.assertEqual(a2_acceptance.node_identifier(LATEST).pattern, a2_acceptance.node_identifier(NEXT).pattern)

    def test_it_is_not_signed_so_the_signed_baseline_is_2026_11_3(self):
        self.assertNotIn(LATEST, signed_versions(w.journal(JOURNAL.read_bytes())[0]))
        self.assertEqual(Baseline.baseline(self, self.ctx(), signed(ANCHOR)), signed(ANCHOR))


class Reviewed_2026_12_2(unittest.TestCase):
    """HAMCP-698: Core 2026.12.2 as a reviewed main anchor, the production Core after 2026.12.1.

    Per-Core owner signing is retired for CI (Josh D17), so the reviewed binding, the lane fixture, the
    lane records and the O3 source record are the whole of its admission; the signed baseline stays 2026.11.3.
    """

    VERSION, PREVIOUS = NEWEST, LATEST
    COMPARISON = None
    RECORDS, PREVIOUS_RECORDS = RECORDS_NEWEST, RECORDS_LATEST
    # The profile files whose bytes moved between the two committed O3 records.
    MOVED = {"homeassistant/components/cloud/google_config.py", "homeassistant/const.py"}

    @classmethod
    def ctx(cls, **changes):
        value = main_ctx(anchor=cls.VERSION, binding=asdict(REVIEWED_CORE_BINDINGS[cls.VERSION]),
                         provenance=fixture(cls.VERSION), predecessor=ANCHOR)
        value.update(changes)
        return value

    def test_the_binding_keeps_the_2026_12_1_semantics_with_its_own_digest(self):
        latest, previous = REVIEWED_CORE_BINDINGS[self.VERSION], REVIEWED_CORE_BINDINGS[self.PREVIOUS]
        self.assertEqual(replace(latest, image_index_digest=previous.image_index_digest), previous)
        self.assertEqual(latest.image_index_digest, fixture(self.VERSION)["image_index_digest"])
        self.assertNotEqual(latest.image_index_digest, previous.image_index_digest)

    def test_prepare_s_lane_guard_lists_no_lane_missing_it(self):
        self.assertEqual(w.lanes_missing_anchor(self.VERSION), [])
        for module in LANES:
            with self.subTest(module=module.__name__), \
                    mock.patch.object(module, "REVIEWED_ANCHORS", module.REVIEWED_ANCHORS - {self.VERSION}):
                self.assertEqual(w.lanes_missing_anchor(self.VERSION), [module.__name__])

    def test_it_is_admitted_over_the_signed_2026_11_3_and_not_over_a_lower_or_unstable_predecessor(self):
        self.assertEqual(e.verify_context(self.ctx(), RUN)["anchor"], self.VERSION)
        self.assertEqual(e.verify_context(self.ctx(), RUN)["predecessor"], ANCHOR)
        for predecessor in (UNREVIEWED, self.VERSION + "b1", "2026.12", ""):
            with self.subTest(predecessor=predecessor), self.assertRaisesRegex(ValueError, "main_predecessor_invalid"):
                e.verify_context(self.ctx(predecessor=predecessor), RUN)

    def test_provenance_and_binding_cannot_be_substituted(self):
        for key, value in (("source_commit", "d" * 40), ("source_tree", "d" * 40), ("source_archive_sha256", "d" * 64)):
            changed = self.ctx(); changed["provenance"][key] = value
            with self.subTest(key=key), self.assertRaisesRegex(ValueError, "main binding provenance mismatch"):
                e.verify_context(changed, RUN)
        # The 2026.12.1 fixture under the 2026.12.2 anchor: another release's provenance.
        with self.assertRaisesRegex(ValueError, "derived binding changes semantics|main binding provenance mismatch"):
            e.verify_context(self.ctx(provenance=fixture(self.PREVIOUS)), RUN)

    def test_every_lane_admits_it_and_refuses_it_without_reviewed_data(self):
        for module in LANES:
            with self.subTest(module=module.__name__):
                self.assertIn(self.VERSION, module.REVIEWED_ANCHORS)
                self.assertEqual(LaneContext.ci(self, module, self.ctx()), (self.ctx(), RUN["GITHUB_SHA"]))
                with mock.patch.object(module, "REVIEWED_ANCHORS", frozenset({PREDECESSOR, ANCHOR, LATEST}) - {self.VERSION}), \
                        self.assertRaises(module.Refusal) as caught:
                    LaneContext.ci(self, module, self.ctx())
                self.assertEqual(str(caught.exception), "lane_anchor_unreviewed")

    def test_lane_provenance_is_its_committed_fixture(self):
        self.assertEqual(lane_host.lane_provenance(self.ctx()), fixture(self.VERSION))
        for key, value in (("source_commit", "d" * 40), ("version", self.PREVIOUS), ("entry_id", "x")):
            changed = self.ctx(); changed["provenance"][key] = value
            with self.subTest(key=key), self.assertRaisesRegex(ValueError, "lane_provenance_mismatch"):
                lane_host.lane_provenance(changed)

    def test_records_are_bound_to_its_fixture_and_differ_from_2026_12_1_in_exactly_the_reviewed_files(self):
        # HAMCP-698 O3: const.py (PATCH_VERSION) is the only lane-profile file that moved (the security lane has
        # none); the reviewed set is pinned so another change refuses review.
        for module, (path, digest, differing) in self.RECORDS.items():
            with self.subTest(module=module.__name__):
                self.assertEqual(hashlib.sha256((ROOT / path).read_bytes()).hexdigest(), digest)
                record = e.read_json(ROOT / path)
                self.assertEqual((record["core_version"], record["source_commit"], record["source_archive_sha256"]),
                                 (self.VERSION, fixture(self.VERSION)["source_commit"], fixture(self.VERSION)["source_archive_sha256"]))
                self.assertEqual([row["path"] for row in record["files"]], profile(module))
                old = {row["path"]: row["sha256"] for row in e.read_json(ROOT / self.PREVIOUS_RECORDS[module][0])["files"]}
                self.assertEqual({row["path"] for row in record["files"] if old[row["path"]] != row["sha256"]}, differing)

    def test_created_object_reads_its_o3_record(self):
        record = e.read_json(CORE_SOURCES / (self.VERSION + ".json"))
        self.assertEqual((record["version"], record["commit"], record["tree"], record["archive_sha256"]),
                         (self.VERSION, fixture(self.VERSION)["source_commit"], fixture(self.VERSION)["source_tree"],
                          fixture(self.VERSION)["source_archive_sha256"]))
        for group in created_object.LANES:
            self.assertLessEqual(set(profile(created_object, group)), set(record["hashes"]))
        # The two committed O3 records differ in the reviewed contract-read files only.
        before = e.read_json(CORE_SOURCES / (self.PREVIOUS + ".json"))["hashes"]
        self.assertEqual(set(before), set(record["hashes"]))
        moved = {path for path in profile_union() if path in before and before[path] != record["hashes"][path]}
        self.assertEqual(moved, self.MOVED)
        if self.COMPARISON:
            previous = e.read_json(CORE_SOURCES / (self.PREVIOUS + ".json"))
            self.assertEqual(e.read_json(ROOT / self.COMPARISON), e.compare_sources(previous, record))

    def test_a_record_that_is_not_its_fixture_s_refuses(self):
        for module in LISTED:
            record = e.read_json(ROOT / self.RECORDS[module][0])
            for key in ("core_version", "source_commit", "source_archive_sha256"):
                with self.subTest(module=module.__name__, key=key):
                    drifted = {**record, key: self.PREVIOUS if key == "core_version" else "d" * (64 if "sha" in key else 40)}
                    directory = scratch(self); path = directory / "record.json"; w.write(path, drifted)
                    with mock.patch.dict(module.ANCHOR_SOURCE_HASHES, {self.VERSION: path}), \
                            self.assertRaises(module.Refusal) as caught:
                        module.source_manifest(directory / "absent.tar.gz", fixture(self.VERSION),
                                               release_commit=fixture(self.VERSION)["source_commit"], anchor=self.VERSION)
                    self.assertEqual(str(caught.exception), PREFIX[module] + "_source_provenance_mismatch")

    def test_the_2026_12_1_record_under_it_refuses(self):
        for module in LISTED:
            with self.subTest(module=module.__name__), \
                    mock.patch.dict(module.ANCHOR_SOURCE_HASHES, {self.VERSION: ROOT / self.PREVIOUS_RECORDS[module][0]}), \
                    self.assertRaises(module.Refusal) as caught:
                module.source_manifest(Path("absent.tar.gz"), fixture(self.VERSION),
                                       release_commit=fixture(self.VERSION)["source_commit"], anchor=self.VERSION)
            self.assertEqual(str(caught.exception), PREFIX[module] + "_source_provenance_mismatch")

    def test_the_a2_matter_identifier_is_reviewed_for_it(self):
        devices = [{"id": "dev-1", "identifiers": [["matter", "deviceid_" + "0" * 16 + "-" + "00000000000000A1"
                                                     + "-MatterNodeDevice"]]}]
        self.assertEqual(a2_acceptance.registry_node_devices(devices, anchor=self.VERSION),
                         a2_acceptance.registry_node_devices(devices, anchor=self.PREVIOUS))
        self.assertEqual(a2_acceptance.node_identifier(self.VERSION).pattern, a2_acceptance.node_identifier(self.PREVIOUS).pattern)

    def test_it_is_not_signed_so_the_signed_baseline_is_2026_11_3(self):
        self.assertNotIn(self.VERSION, signed_versions(w.journal(JOURNAL.read_bytes())[0]))
        self.assertEqual(Baseline.baseline(self, self.ctx(), signed(ANCHOR)), signed(ANCHOR))


class Reviewed_2026_12_3(Reviewed_2026_12_2):
    """HAMCP-867: Core 2026.12.3 as the candidate anchor, checked exactly as 2026.12.2 is."""

    VERSION, PREVIOUS = CANDIDATE, NEWEST
    COMPARISON = "docs/evidence/hamcp867/source-comparison.json"
    RECORDS, PREVIOUS_RECORDS = RECORDS_CANDIDATE, RECORDS_NEWEST
    MOVED = {"homeassistant/components/conversation/chat_log.py",
             "homeassistant/components/marketplace/repositories/base.py",
             "homeassistant/components/matter/lock.py",
             "homeassistant/components/template/config.py",
             "homeassistant/components/zha/__init__.py",
             "homeassistant/components/zwave_js/helpers.py",
             "homeassistant/const.py",
             "homeassistant/core.py"}


class Reviewed_2026_12_4(Reviewed_2026_12_2):
    """HAMCP-950: Core 2026.12.4 as the current anchor, checked exactly as 2026.12.2 is."""

    VERSION, PREVIOUS = CURRENT, CANDIDATE
    COMPARISON = "docs/evidence/hamcp950/source-comparison.json"
    RECORDS, PREVIOUS_RECORDS = RECORDS_CURRENT, RECORDS_CANDIDATE
    MOVED = {"homeassistant/const.py"}


class LocalModeUnchanged(unittest.TestCase):
    """Local mode keeps 2026.11.0: a CI marker still refuses, whatever anchor its context names."""

    def test_a_2026_11_3_context_in_local_mode_refuses_before_any_command(self):
        directory = scratch(self)
        context = directory / "context.json"; context.write_bytes(e.canonical(main_ctx()))
        argv = ["--mode", "local", "--pull", "never", "--journal", str(JOURNAL),
                "--source-archive", "archive", "--run-dir", str(directory / "run")]
        for module in (*LANES, a2):
            extra = ["--lane", "scene_create_delete"] if module is created_object else []
            with self.subTest(module=module.__name__), \
                    mock.patch.dict(os.environ, {"CORE_EVIDENCE_CONTEXT": str(context)}, clear=True), \
                    mock.patch.object(module, "command", side_effect=Reached), \
                    mock.patch.object(a1, "command", side_effect=Reached), \
                    mock.patch.object(a1 if module is a2 else module, "inputs", side_effect=Reached), \
                    self.assertRaises(module.Refusal) as caught:
                module._main(argv + extra)
            self.assertEqual(str(caught.exception), "local_only_closed_lane")
            self.assertFalse((directory / "run").exists())

    def test_the_local_journal_pin_still_refuses_another_journal(self):
        directory = scratch(self)
        journal = directory / "journal.json"; journal.write_bytes(JOURNAL.read_bytes() + b"\n")
        for module in LISTED:
            with self.subTest(module=module.__name__), \
                    mock.patch.object(module, "source_manifest", side_effect=Reached), \
                    self.assertRaises(module.Refusal) as caught:
                module.inputs(journal, journal)
            self.assertEqual(str(caught.exception), "input_hash_mismatch")

    def test_local_constants_are_2026_11_0(self):
        for module in LANES:
            with self.subTest(module=module.__name__):
                self.assertEqual(module.VERSION, PREDECESSOR)


if __name__ == "__main__":
    unittest.main()
