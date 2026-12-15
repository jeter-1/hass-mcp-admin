"""Offline HAMCP-231 thread_matter_topology lane boundaries; no Docker, network or production key."""
import copy
import hashlib
import io
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tarfile
import tempfile
import unittest
from unittest.mock import AsyncMock, patch
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import core_thread_matter_topology_local as lane
import thread_matter_topology_contract_acceptance as acceptance
from core_release_evidence import groups, manifest, passing_subset
from ha_mcp_engineering.errors import HomeAssistantApiError
from ha_mcp_engineering.native_reads import service as native_service
from ha_mcp_engineering.thread_matter_topology import (
    DATASETS, LIST_DATASETS_COMMAND, NETWORK_TOPOLOGY_COMMAND, PAYLOADS, TOPOLOGY, SectionOutcome,
    TopologyError)

GENERATOR = ROOT / "docs/evidence/hamcp231/lane/generate_source_records.py"
ARCHIVES = {v: ROOT / f".artifacts/inputs/core-{v}.tar.gz" for v in ("2026.10.3", "2026.11.0")}
PROVENANCE = json.loads((ROOT / "tests/fixtures/core_2026_11_0_lane_provenance.json").read_text())


def decode(encoded):
    data, items, index = bytes.fromhex(encoded), {}, 0
    while index < len(data):
        tag, length = data[index], data[index + 1]
        items[tag] = data[index + 2:index + 2 + length]
        index += 2 + length
    return items


class Contracts(unittest.TestCase):
    def test_mapping_never_adds_unsigned_capability_or_lends_another_group(self):
        ref = acceptance.reference()
        self.assertEqual(ref["contract_fingerprint"], lane.CONTRACT_FINGERPRINT)
        self.assertEqual(ref["capability_id"], lane.CAPABILITY)
        self.assertEqual(groups()["thread_matter_topology"], [ref["capability_id"]])
        self.assertEqual(passing_subset([], {"thread_matter_topology": True}), [])
        for other in ("general", "helper_value", "marketplace_read"):
            self.assertEqual(passing_subset([ref], {other: True}), [])
        self.assertEqual(passing_subset([ref], {"thread_matter_topology": True}), [ref])
        self.assertEqual(passing_subset([ref], {"thread_matter_topology": False}), [])

    def test_groups_file_places_thread_matter_after_marketplace_before_security_metadata(self):
        # New groups go before security_metadata, which the HAMCP-134 test pins last.
        names = list(json.loads((ROOT / "ci/core-evidence-groups.json").read_text()))
        self.assertEqual(names[names.index("marketplace_read") + 1], "thread_matter_topology")
        self.assertLess(names.index("thread_matter_topology"), names.index("security_metadata"))

    def test_manifest_profile_matches_committed_source_hashes(self):
        proof = json.loads(lane.SOURCE_HASHES.read_text())
        profile = manifest()["profiles"][lane.CAPABILITY]
        self.assertEqual(profile, [row["path"] for row in proof["files"]])
        self.assertEqual(profile, sorted(set(profile)))
        self.assertTrue(set(profile) <= set(manifest()["paths"]))
        self.assertEqual((proof["core_version"], proof["source_commit"], proof["source_archive_sha256"]),
                         (lane.VERSION, PROVENANCE["source_commit"], PROVENANCE["source_archive_sha256"]))
        for path in ("homeassistant/components/thread/websocket_api.py",
                     "homeassistant/components/thread/dataset_store.py",
                     "homeassistant/components/matter/api.py",
                     "homeassistant/components/websocket_api/connection.py",
                     "homeassistant/bootstrap.py"):
            self.assertIn(path, profile)
        record = json.loads((ROOT / "docs/evidence/hamcp315/core-sources/2026.11.0.json").read_text())
        for row in proof["files"]:
            self.assertEqual(record["hashes"][row["path"]], row["sha256"])

    @unittest.skipUnless(all(p.is_file() for p in ARCHIVES.values()), "exact Core archives not staged")
    def test_generator_reproduces_committed_records(self):
        args = [arg for v, p in ARCHIVES.items() for arg in ("--archive", f"{v}={p}")]
        result = subprocess.run([sys.executable, "-I", str(GENERATOR), *args, "--check"],
                                capture_output=True, text=True, timeout=300)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_configuration_loads_thread_and_never_matter(self):
        lines = lane.CONFIG.splitlines()
        self.assertIn("thread:", lines)
        top = {line.split(":")[0] for line in lines if line and not line.startswith(" ")}
        self.assertIn("thread", top)
        self.assertNotIn("matter", top)  # Matter stays not set up: no config entry, no YAML key.
        self.assertIn("default_config:", lines)

    def test_lane_names_and_port_are_distinct_from_marketplace(self):
        import core_marketplace_read_local as marketplace
        for name in ("LANE", "CORE", "NETWORK", "LABEL", "RECEIPT"):
            self.assertNotEqual(getattr(lane, name), getattr(marketplace, name), name)
        self.assertEqual(lane.PORTS, (18124,))
        self.assertFalse(set(lane.PORTS) & set(marketplace.PORTS))
        self.assertIn("thread_matter_topology", lane.diagnostics.LANES)

    def test_images_are_exact_core_and_fixture_only(self):
        core, fixture = lane.images()
        self.assertTrue(core.startswith("ghcr.io/home-assistant/home-assistant:2026.11.0@sha256:"))
        self.assertTrue(core.endswith(PROVENANCE["image_index_digest"]))
        self.assertEqual(fixture, lane.host.FIXTURE_IMAGE)

    def test_cached_image_requires_exact_repo_digest(self):
        def reply(digests):
            return subprocess.CompletedProcess([], 0, json.dumps([{"Id": "config", "RepoDigests": digests}]).encode())
        with patch.object(lane, "command", return_value=reply(["repo@sha256:other"])):
            with self.assertRaisesRegex(lane.Refusal, "cached_image_digest_mismatch"):
                lane.cached_image("repo:tag@sha256:exact")
        with patch.object(lane, "command", return_value=reply(["repo@sha256:exact"])):
            self.assertEqual(lane.cached_image("repo:tag@sha256:exact"), "config")


class SyntheticDatasets(unittest.TestCase):
    def test_tlv_is_complete_and_credentials_are_fresh_per_run(self):
        first = acceptance.synthetic_dataset("HAMCP-231-A", 15)
        second = acceptance.synthetic_dataset("HAMCP-231-A", 15)
        items = decode(first["tlv"])
        self.assertEqual(set(items), {0, 1, 2, 3, 4, 5, 7, 14})
        self.assertEqual(int.from_bytes(items[0], "big"), 15)
        self.assertEqual(items[1].hex(), first["pan_id"])
        self.assertNotEqual(first["pan_id"], "ffff")
        self.assertEqual(items[2].hex(), first["extended_pan_id"])
        self.assertEqual(items[3].decode(), "HAMCP-231-A")
        self.assertEqual((len(items[4]), len(items[5])), (16, 16))
        self.assertEqual(first["canaries"], (items[5].hex(), items[4].hex(), first["tlv"]))
        self.assertEqual(items[7][:1], b"\xfd")
        self.assertEqual(int.from_bytes(items[14], "big") >> 16, 1)
        self.assertNotEqual(first["canaries"][:2], second["canaries"][:2])
        self.assertNotEqual(first["extended_pan_id"], second["extended_pan_id"])

    def test_leak_check_is_case_insensitive(self):
        canary = "ab" * 16
        self.assertEqual(acceptance.leaks({"x": canary.upper()}, (canary,)), [0])
        self.assertEqual(acceptance.leaks({"x": "clean"}, (canary, "")), [])

    def test_payloads_and_invalid_argument_matrix(self):
        self.assertEqual(dict(PAYLOADS[TOPOLOGY]), {"type": NETWORK_TOPOLOGY_COMMAND, "refresh": False})
        self.assertIn({"refresh": False}, acceptance.INVALID_ARGUMENTS)
        self.assertIn({"refresh": True}, acceptance.INVALID_ARGUMENTS)
        for arguments in acceptance.INVALID_ARGUMENTS:
            with self.subTest(arguments=arguments), self.assertRaises(TopologyError) as caught:
                acceptance.validate_arguments(arguments)
            self.assertEqual(caught.exception.reason, "invalid_arguments")


class Inputs(unittest.TestCase):
    """Refusals before any container: hashes, fingerprint, manifest, sequence."""

    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.root = Path(self.directory.name)
        self.profile = ["homeassistant/a.py", "homeassistant/b.py"]
        self.content = {p: ("synthetic " + p).encode() for p in self.profile}
        self.archive = self.root / "archive.tar.gz"
        prefix = "core-" + PROVENANCE["source_commit"]
        with tarfile.open(self.archive, "w:gz") as tar:
            for path, data in self.content.items():
                info = tarfile.TarInfo(prefix + "/" + path)
                info.size = len(data)
                tar.addfile(info, io.BytesIO(data))
        self.manifest = self.root / "manifest.json"
        self.hashes = self.root / "hashes.json"
        self.write(self.profile, {p: hashlib.sha256(d).hexdigest() for p, d in self.content.items()})

    def tearDown(self):
        self.directory.cleanup()

    def write(self, profile, hashes, **overrides):
        self.manifest.write_text(json.dumps({"paths": self.profile, "profiles": {lane.CAPABILITY: profile}}))
        record = {"core_version": lane.VERSION, "source_commit": PROVENANCE["source_commit"],
                  "source_archive_sha256": PROVENANCE["source_archive_sha256"],
                  "files": [{"path": p, "sha256": h} for p, h in hashes.items()], **overrides}
        self.hashes.write_text(json.dumps(record))

    def source(self):
        with patch.object(lane, "MANIFEST", self.manifest), patch.object(lane, "SOURCE_HASHES", self.hashes):
            return lane.source_manifest(self.archive, PROVENANCE)

    def test_exact_source_hashes_pass(self):
        self.assertEqual(self.source()["profile_paths"], 2)

    def test_missing_manifest_profile_or_record_refuses(self):
        self.manifest.write_text(json.dumps({"paths": self.profile, "profiles": {}}))
        with patch.object(lane, "MANIFEST", self.manifest), patch.object(lane, "SOURCE_HASHES", self.hashes):
            with self.assertRaisesRegex(lane.Refusal, "thread_matter_manifest_missing"):
                lane.source_manifest(self.archive, PROVENANCE)
        self.write(self.profile, {})
        self.hashes.unlink()
        with self.assertRaisesRegex(lane.Refusal, "thread_matter_manifest_missing"):
            self.source()

    def test_hash_mismatch_refuses(self):
        self.write(self.profile, {self.profile[0]: "0" * 64,
                                  self.profile[1]: hashlib.sha256(self.content[self.profile[1]]).hexdigest()})
        with self.assertRaisesRegex(lane.Refusal, "thread_matter_source_hash_mismatch"):
            self.source()

    def test_profile_and_record_must_list_identical_paths(self):
        hashes = {p: hashlib.sha256(d).hexdigest() for p, d in self.content.items()}
        self.write(self.profile[:1], hashes)
        with self.assertRaisesRegex(lane.Refusal, "thread_matter_manifest_mismatch"):
            self.source()

    def test_record_for_another_core_refuses(self):
        hashes = {p: hashlib.sha256(d).hexdigest() for p, d in self.content.items()}
        self.write(self.profile, hashes, core_version="2026.10.3")
        with self.assertRaisesRegex(lane.Refusal, "thread_matter_source_provenance_mismatch"):
            self.source()

    def digests(self, journal=lane.JOURNAL_SHA256):
        self.journal = self.root / "journal"
        self.journal.write_bytes(b"synthetic journal")
        return lambda path: journal if Path(path) == self.journal else PROVENANCE["source_archive_sha256"]

    def test_input_hash_mismatch_refuses(self):
        with patch.object(lane, "sha256", side_effect=self.digests("0" * 64)):
            with self.assertRaisesRegex(lane.Refusal, "input_hash_mismatch"):
                lane.inputs(self.journal, self.archive)

    def test_wrong_fingerprint_refuses_before_journal(self):
        reference = {**acceptance.reference(), "contract_fingerprint": "sha256:" + "0" * 64}
        with patch.object(lane, "sha256", side_effect=self.digests()), \
                patch.object(lane, "compiled_reference", return_value=reference), \
                patch.object(lane, "source_manifest") as sources:
            with self.assertRaisesRegex(lane.Refusal, "profile_fingerprint_mismatch"):
                lane.inputs(self.journal, self.archive)
            sources.assert_not_called()

    def test_predecessor_already_carrying_topology_refuses(self):
        import prepare_core_release_registry as prepare
        refs = [{"capability_id": "core.x%d" % i} for i in range(31)] + [acceptance.reference()]
        entry = SimpleNamespace(version=lane.VERSION, to_mapping=lambda: {**PROVENANCE, "capabilities": refs})
        parsed = SimpleNamespace(accepted=SimpleNamespace(sequence=17, entries=[entry]))
        with patch.object(lane, "sha256", side_effect=self.digests()), \
                patch.object(lane, "source_manifest", return_value={}), \
                patch("core_registry_one_tap.load_public_key", return_value=None), \
                patch.object(prepare, "require_known_contracts"), \
                patch.object(prepare, "parse_journal", return_value=parsed):
            with self.assertRaisesRegex(lane.Refusal, "predecessor_capabilities_mismatch"):
                lane.inputs(self.journal, self.archive)


class Orchestration(unittest.TestCase):
    def run_lane(self, *, exercise_error=None, cleanup_error=False, dirty=False, existing=False,
                 ports_override=None, exercise_result=None):
        calls, resources = [], {}

        def command(*args, **kwargs):
            calls.append(args)
            stdout, code = b"", 0
            if args[:2] == ("git", "status"):
                stdout = b" M source.py" if dirty else b""
            elif args[:2] == ("git", "rev-parse"):
                stdout = b"a" * 40
            elif "inspect" in args:
                code = 0 if existing else 1
            elif args[:3] == ("docker", "network", "create"):
                resources[lane.NETWORK] = True
            elif args[:2] == ("docker", "run"):
                resources[lane.CORE] = True
            elif args[:2] == ("docker", "rm") or args[:3] == ("docker", "network", "rm"):
                resources.pop(args[-1], None)
            return subprocess.CompletedProcess(args, code, stdout)

        def inspect(kind, name, run_id):
            if name not in resources:
                return None
            if kind == "network":
                return {"Driver": "bridge", "Internal": False}
            ports = {"8123/tcp": [{"HostIp": "127.0.0.1", "HostPort": "18124"}]}
            return {"NetworkSettings": {"Networks": {lane.NETWORK: {}},
                    "Ports": ports if ports_override is None else ports_override}}

        def remove(args, *_):
            if cleanup_error:
                raise lane.Refusal("cleanup_failed")
            shutil.rmtree(args.directory)
        reference = acceptance.reference()
        passed = exercise_result or {"result": "PASS", "profile": reference}
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / ".artifacts").mkdir()
            out = root / ".artifacts" / "run"
            argv = ["--mode", "local", "--pull", "never", "--journal", "journal",
                    "--source-archive", "archive", "--run-dir", str(out)]
            with patch.dict(os.environ, {}, clear=True), \
                 patch.object(lane, "ROOT", root), \
                 patch.object(lane, "command", side_effect=command), \
                 patch.object(lane, "inputs", return_value=({}, reference, {"manifest_sha256": "m" * 64,
                              "source_hashes_sha256": "s" * 64, "profile_paths": 38})), \
                 patch.object(lane, "images", return_value=("core@sha256:a", lane.host.FIXTURE_IMAGE)), \
                 patch.object(lane, "cached_image", return_value="config"), \
                 patch.object(lane.resources, "wait_for_admission", return_value={"other_heavy_jobs": 0}), \
                 patch.object(lane, "inspect_owned", side_effect=inspect), \
                 patch.object(lane.host, "local_remove", side_effect=remove), \
                 patch.object(lane, "require_free_ports"), patch.object(lane.signal, "signal"), \
                 patch.object(lane.diagnostics, "_raw_log", return_value=False), \
                 patch.object(lane, "exercise", new=AsyncMock(side_effect=exercise_error,
                              return_value=passed)) as exercise, \
                 patch("sys.stdout", new_callable=io.StringIO):
                if dirty or existing:
                    with self.assertRaises(lane.Refusal):
                        lane.main(argv)
                    self.assertFalse(out.exists())
                    self.assertFalse(any(c[:2] in {("docker", "run"), ("docker", "rm")} for c in calls))
                    return
                code = lane.main(argv)
                if ports_override is not None:
                    exercise.assert_not_called()
                result = json.loads((out / lane.RECEIPT).read_text())
                self.assertEqual(os.environ["REAL_HA_URL"], "http://127.0.0.1:18124")
            self.assertFalse(resources)
            runs = [c for c in calls if c[:2] == ("docker", "run")]
            self.assertLessEqual(len(runs), 1)  # Core only: no ha-mcp and no Matter Server container.
            for call in runs:
                self.assertEqual(call[call.index("--pull") + 1], "never")
                self.assertIn("127.0.0.1:18124:8123", call)
                self.assertEqual(call[call.index("--memory") + 1], "2g")
            return code, result

    def test_pass_binds_fingerprint_and_requires_cleanup(self):
        code, result = self.run_lane()
        self.assertEqual(code, 0)
        self.assertEqual(result["result"], "PASS")
        self.assertTrue(result["cleanup"]["clean"])
        self.assertEqual(result["contract_fingerprint"], lane.CONTRACT_FINGERPRINT)
        self.assertEqual(result["profile_reference"], acceptance.reference())
        self.assertEqual((result["model"], result["group"], result["core_version"]),
                         ("core-thread-matter-topology-local-evidence-v1", "thread_matter_topology", "2026.11.0"))
        self.assertFalse(result["network_posture"]["egress_required_by_capability"])

    def test_receipt_profile_drift_withholds(self):
        drift = {**acceptance.reference(), "contract_fingerprint": "sha256:" + "1" * 64}
        code, result = self.run_lane(exercise_result={"result": "PASS", "profile": drift})
        self.assertEqual((code, result["result"]), (1, "WITHHELD"))

    def test_wildcard_mapping_refuses_before_readiness(self):
        code, result = self.run_lane(ports_override={"8123/tcp": [{"HostIp": "0.0.0.0", "HostPort": "18124"}]})
        self.assertEqual(code, 1)
        self.assertEqual((result["failure"]["lane"], result["failure"]["stage"], result["failure"]["check"]),
                         ("thread_matter_topology", "container_start", "port_mapping"))
        self.assertTrue(result["cleanup"]["clean"])

    def test_lane_failure_withholds_redacts_and_still_cleans(self):
        code, result = self.run_lane(exercise_error=AssertionError("synthetic-private-text"))
        self.assertEqual((code, result["result"]), (1, "WITHHELD"))
        self.assertTrue(result["cleanup"]["clean"])
        self.assertNotIn("synthetic-private-text", json.dumps(result))

    def test_cleanup_failure_overrides_pass(self):
        code, result = self.run_lane(cleanup_error=True)
        self.assertEqual((code, result["result"]), (1, "WITHHELD"))
        self.assertFalse(result["cleanup"]["clean"])

    def test_dirty_checkout_or_prior_run_never_starts(self):
        self.run_lane(dirty=True)
        self.run_lane(existing=True)


class RunningIdentity(unittest.IsolatedAsyncioTestCase):
    async def exercise(self, observed):
        import real_ha_contract_tests as harness
        with tempfile.TemporaryDirectory() as directory, lane.diagnostics.lane("thread_matter_topology"), \
                patch.object(harness, "UPSTREAM_IMAGE", ""), \
                patch.object(harness, "bootstrap_disposable_admin", new=AsyncMock(return_value="synthetic-token")), \
                patch.object(harness, "wait_for_runtime_ready", new=AsyncMock(return_value=observed)), \
                patch.object(acceptance, "run", new=AsyncMock()) as accept:
            with self.assertRaises(lane.Refusal) as caught:
                await lane.exercise(Path(directory), {}, "core", "run", "2g")
            accept.assert_not_called()
            return caught.exception

    async def test_wrong_running_core_version_refuses_before_acceptance(self):
        exc = await self.exercise({"version": "2026.10.3", "components": ["thread"]})
        self.assertEqual(str(exc), "running_core_version_mismatch")
        self.assertEqual(exc._local_lane_check, ("image_verify", "running_identity"))

    async def test_thread_missing_or_matter_loaded_refuses_before_acceptance(self):
        for components in ([], ["thread", "matter"], ["matter"]):
            with self.subTest(components=components):
                exc = await self.exercise({"version": "2026.11.0", "components": components})
                self.assertEqual(str(exc), "running_integration_set_mismatch")


class AcceptanceScript(unittest.IsolatedAsyncioTestCase):
    """Exercise the script with a synthetic Core/transport; never Core evidence."""

    async def run_acceptance(self, *, predecessor_available=False, matter_loaded=False, store_extra=None,
                             echo_source=False, radio_adds_dataset=False, entry_adds_dataset=False):
        created, sent_frames, store = [], [], []

        class Runtime:
            def __init__(self):
                self.signed = bool(created)
                self.current_observation = SimpleNamespace(version="2026.11.0")
                created.append(self)

            def configure(self, *a, **kw):
                pass

            async def reconcile_once(self, _reason):
                pass

            def route_status(self, _caps):
                return {"available": self.signed or predecessor_available, "generation": 1}

            def acquire(self, caps, target=None):
                assert caps == (acceptance.CAPABILITY,) and target is None
                return "lease" if self.signed or predecessor_available else None

            def consume(self, lease):
                return "commit"

            def revalidate(self, lease, commits):
                return True

            def finish(self, commits):
                return True

            def release(self, lease):
                pass

            def health_snapshot(self):
                return {"fallback_count": 0}

        def listed():
            records = [dict(record, **(store_extra or {})) for record in store]
            if echo_source:
                for record in records:
                    record["network_name"] = record["source"]
            return {"datasets": records}

        async def read(reader, *, sections, core_version, authorize, on_dispatch, on_sent):
            authorize()
            if core_version != "2026.11.0":
                raise TopologyError("identity_mismatch")
            outcomes = {}
            for section in sections:
                command = PAYLOADS[section]["type"]
                authorize()
                on_dispatch(command)
                sent_frames.append(command)
                on_sent(command)
                outcome = outcomes[section] = SectionOutcome(section, dispatched=True)
                if section == DATASETS:
                    outcome.result = listed()
                else:
                    outcome.reason = "matter_not_loaded"
            authorize()
            return outcomes

        async def raw(_self, payload):
            kind = payload["type"]
            if kind == LIST_DATASETS_COMMAND:
                return {"success": True, "result": listed() if store else {"datasets": []}}
            if kind == acceptance.ADD_DATASET_COMMAND:
                items = decode(payload["tlv"])
                store.append({
                    "channel": int.from_bytes(items[0], "big"), "created": "2026-11-09T12:00:00.000001+00:00",
                    "dataset_id": "01JSYNTHETIC%014d" % len(store), "extended_pan_id": items[2].hex(),
                    "network_name": items[3].decode(), "pan_id": items[1].hex(), "preferred": False,
                    "preferred_border_agent_id": None, "preferred_extended_address": None,
                    "source": payload["source"]})
                return {"success": True, "result": {"result": "stored"}}
            if kind == NETWORK_TOPOLOGY_COMMAND:
                assert payload == {"type": kind, "refresh": False}
                if matter_loaded:
                    return {"success": True, "result": {"nodes": [], "connections": []}}
                return {"success": False, "error": {"code": "unknown_command"}}
            raise AssertionError(kind)

        async def radio_step(*_args):
            if radio_adds_dataset:  # a radio read that wrote to the store
                store.append(dict(store[0], dataset_id="01JSYNTHETICRADIO0000"))
            return RADIO_SUMMARY

        async def entry_step(_configured, _runtime, _canaries, radio):
            if entry_adds_dataset and radio == "zigbee":  # an entry radio read that wrote to the store
                store.append(dict(store[0], dataset_id="01JSYNTHETICENTRY0000"))
            return {"radio": radio}

        registry = SimpleNamespace(refresh=AsyncMock(return_value=True))
        # The raw client refuses any socket but its lane's own (HAMCP-364); its command is patched below.
        configured = SimpleNamespace(websocket_url=acceptance.RAW_CORE_URL, ha_token="synthetic-token",
                                     access_secret="synthetic-secret")
        refs = [{"capability_id": f"core.synthetic_{i}"} for i in range(32)]
        with tempfile.TemporaryDirectory() as directory, \
                patch.object(acceptance, "CoreRuntime", side_effect=Runtime), \
                patch.object(acceptance, "CoreReleaseRegistry", return_value=registry), \
                patch.object(acceptance, "prepare_candidate", return_value={}), \
                patch.object(acceptance, "sign_candidate", return_value=b"{}"), \
                patch.object(acceptance, "canonical_json", return_value=b"{}"), \
                patch.object(acceptance.TopologyReader, "read", new=read), \
                patch.object(acceptance.RawCore, "command", new=raw), \
                patch.object(acceptance, "radio_health", new=AsyncMock(side_effect=radio_step)) as radios, \
                patch.object(acceptance, "entry_radio_health", new=AsyncMock(side_effect=entry_step)) as entries, \
                patch.object(acceptance, "close_disposable_authority", new=AsyncMock()) as close:
            result = await acceptance.run(configured, {"version": "2026.11.0", "capabilities": refs},
                                          Path(directory), mode="local")
        self.assertEqual(close.await_count, 2)
        # HAMCP-747: the radio step runs once, on the extended runtime, with every canary.
        radios.assert_awaited_once()
        (called, runtime, canaries), _ = radios.await_args
        self.assertIs(called, configured)
        self.assertIs(runtime, created[-1])
        self.assertTrue(runtime.signed)
        self.assertEqual(len(canaries), 8)
        self.assertIn("synthetic-token", canaries)
        # HAMCP-675 A3: then Z-Wave and Zigbee, each alone, on the same runtime and canaries.
        self.assertEqual([call.args for call in entries.await_args_list],
                         [(configured, runtime, canaries, "zwave"), (configured, runtime, canaries, "zigbee")])
        return result, sent_frames

    async def test_pass_scenario_counts_and_refusals(self):
        result, sent = await self.run_acceptance()
        self.assertEqual(result["result"], "PASS")
        self.assertEqual(result["authority_transition"], [32, 33])
        self.assertEqual(result["predecessor_reads"], 0)
        self.assertEqual(result["seeded_datasets"], 2)
        self.assertEqual(result["topology"]["datasets_status"], "ok")
        self.assertEqual(result["topology"]["topology_status"], "matter_not_loaded")
        self.assertEqual(result["topology"]["partial_reasons"], ["section_unavailable", "sanitized_text"])
        self.assertEqual(result["topology"]["withheld_identifier_field_count"], 1)
        self.assertEqual(result["commands_sent"], [LIST_DATASETS_COMMAND, NETWORK_TOPOLOGY_COMMAND,
                                                   LIST_DATASETS_COMMAND, NETWORK_TOPOLOGY_COMMAND])
        self.assertEqual(sent, result["commands_sent"])
        self.assertNotIn(acceptance.ADD_DATASET_COMMAND, sent)
        self.assertEqual(result["scope"]["a2_success_lane"], "not_run_pending_matter_server_stub")
        self.assertEqual((result["canary_leaks"], result["topology_refresh"]), (0, False))
        self.assertEqual(result["profile"], acceptance.reference())
        self.assertEqual(result["radio_health"], RADIO_SUMMARY)
        self.assertEqual(result["entry_radio_health"], {"zwave": {"radio": "zwave"}, "zigbee": {"radio": "zigbee"}})
        self.assertEqual(result["scope"]["a3_entry_radios"], "no_integration_only_network_commands_not_exercised")
        self.assertFalse(result["production_authority"])

    async def test_a_store_changed_by_the_radio_step_fails_the_lane(self):
        with self.assertRaises(AssertionError):
            await self.run_acceptance(radio_adds_dataset=True)

    async def test_a_store_changed_by_an_entry_radio_step_fails_the_lane(self):
        with self.assertRaises(AssertionError):
            await self.run_acceptance(entry_adds_dataset=True)

    async def test_predecessor_admission_fails_the_lane(self):
        with self.assertRaises(AssertionError):
            await self.run_acceptance(predecessor_available=True)

    async def test_matter_set_up_fails_the_lane(self):
        # This lane proves only the not-set-up case; a loaded Matter is out of scope.
        with self.assertRaises(AssertionError):
            await self.run_acceptance(matter_loaded=True)

    async def test_credential_bearing_store_fails_the_lane(self):
        # A section carrying a TLV key is refused whole, so the A1 success lane fails.
        with self.assertRaises(AssertionError):
            await self.run_acceptance(store_extra={"tlv": "00"})

    async def test_secret_text_in_a_kept_field_is_withheld_not_leaked(self):
        # Echoing the canary source into network_name changes the withheld
        # count; the lane refuses rather than accepting a different projection.
        with self.assertRaises((AssertionError, KeyError)):
            await self.run_acceptance(echo_source=True)


# HAMCP-747 (ruling E0 (i)): the radio step, against a synthetic Core client and lease runtime.
RADIO_SUMMARY = {"tool": "get_system_health", "parts": {"datasets": "ok"}}
RADIO_TOKEN = "SYNTHETIC_RADIO_STEP_TOKEN"
RADIO_SECRET = "SYNTHETIC_RADIO_STEP_SECRET"
NETWORK_KEY = "5ca1ab1e" * 4  # a synthetic 16-byte key, as hex


def radio_dataset(index, source):
    return {"channel": 15, "created": "2026-12-01T10:00:00.000000+00:00",
            "dataset_id": f"01SYNTHETICRADIOSTEP{index:06d}", "extended_pan_id": f"{index:016x}",
            "network_name": f"HAMCP-231-{'AB'[index]}", "pan_id": f"{index + 1:04x}", "preferred": False,
            "preferred_border_agent_id": None, "preferred_extended_address": None, "source": source}


def lane_entry(entry_id, domain, state="loaded"):
    return {"entry_id": entry_id, "domain": domain, "title": "Synthetic", "state": state, "source": "user",
            "supports_options": False, "disabled_by": None}


def radio_router(key):
    return {"type": "router_discovered", "key": key, "data": {
        "instance_name": "Synthetic._meshcop._udp.local.", "addresses": ["192.0.2.7"],
        "border_agent_id": "0f1e2d3c4b5a69780f1e2d3c4b5a6977", "brand": "synthetic_brand",
        "extended_address": "aa11bb22cc33dd77", "extended_pan_id": "1111222233334444",
        "model_name": "Synthetic Model", "network_name": "Synthetic Mesh", "server": "synthetic.local.",
        "thread_version": "1.3.0", "unconfigured": None, "vendor_name": "Synthetic Vendor"}}


class RadioCore:
    """One synthetic Core: replies by command, and every command it was sent."""

    def __init__(self):
        from tests.test_hamcp591_native_system_health import stream
        self.received = []
        self.replies = {
            "system_health/info": stream(),
            "thread/list_datasets": {"datasets": [radio_dataset(0, "hamcp231 clean"),
                                                  radio_dataset(1, "hamcp231 " + NETWORK_KEY)]},
            "otbr/info": HomeAssistantApiError(details={"provider_error_code": "unknown_command"}),
            "thread/discover_routers": {"events": [radio_router("synthetic-a")], "end": "quiet",
                                        "truncated": False},
            # HAMCP-675 A3: a house with neither zwave_js nor zha, as on the lane.
            "config_entries/get": [lane_entry("01SYNTHLANEENTRY0000000000A", "met")],
            "zwave_js/network_status": HomeAssistantApiError(details={"provider_error_code": "not_found"}),
            "zha/devices": [],
        }

    def client(self, configured):
        core = self

        class Client:
            async def _reply(self, command):
                core.received.append(command)
                value = core.replies[command]
                if isinstance(value, BaseException):
                    raise value
                return copy.deepcopy(value)

            async def command(self, payload):
                return await self._reply(payload["type"])

            async def read_system_health(self):
                return await self._reply("system_health/info")

            async def read_thread_routers(self):
                return await self._reply("thread/discover_routers")

            async def read_zwave_network_status(self, entry_id):
                return await self._reply("zwave_js/network_status")

            async def read_zha_devices(self):
                return await self._reply("zha/devices")
        return Client()


class LeaseRuntime:
    """A disposable lease: what was acquired, consumed, revalidated and closed."""

    def __init__(self, available=("core.basic_websocket_read",)):
        self.available = frozenset(available)
        self.current_observation = SimpleNamespace(version="2026.12.2")
        self.acquired, self.finished, self.released, self.revalidated = [], [], [], 0

    def route_status(self, requirements):
        return {"available": set(requirements) <= self.available, "generation": 1}

    def acquire(self, requirements, target=None):
        self.acquired.append(tuple(requirements))
        return "lease" if set(requirements) <= self.available else None

    def consume(self, lease):
        return ("commit",)

    def revalidate(self, lease, commits):
        self.revalidated += 1
        return True

    def finish(self, commits):
        self.finished.append(commits)
        return True

    def release(self, lease):
        self.released.append(lease)


class RadioStep(unittest.IsolatedAsyncioTestCase):
    """The lane's radio step on synthetic data; never Core evidence."""

    def setUp(self):
        self.core, self.runtime = RadioCore(), LeaseRuntime()
        self.configured = SimpleNamespace(ha_token=RADIO_TOKEN, access_secret=RADIO_SECRET,
                                          upstream_dashboard_mcp_url="", websocket_url="ws://127.0.0.1:9/ws")
        self.canaries = (NETWORK_KEY, RADIO_TOKEN, RADIO_SECRET)
        search = patch.multiple(acceptance.native_search.SEARCH, session_factory=None, known_secrets=())
        search.start()
        self.addCleanup(search.stop)

    async def step(self):
        return await acceptance.radio_health(self.configured, self.runtime, self.canaries, client=self.core.client)

    async def test_the_step_passes_inside_its_own_lease(self):
        summary = await self.step()
        commands = ["system_health/info", "thread/list_datasets", "otbr/info", "thread/discover_routers"]
        self.assertEqual(self.core.received, commands)
        self.assertEqual(summary["commands_sent"], commands)
        # The step names its radio, so a later radio in the tool is not read here.
        self.assertEqual(summary["arguments"], {"include_radios": True, "radio": "thread"})
        self.assertEqual(self.runtime.acquired, [acceptance.HEALTH_LEASE])
        self.assertEqual((self.runtime.finished, self.runtime.released), ([("commit",)], []))
        self.assertEqual(summary["parts"], {"datasets": "ok", "otbr": "integration_not_loaded",
                                            "border_routers": "ok"})
        self.assertEqual((summary["datasets_total"], summary["routers_seen"], summary["router_window_end"]),
                         (2, 1, "quiet"))
        self.assertEqual((summary["thread_outcome"], summary["radios_outcome"], summary["withheld_text_count"]),
                         ("partial", "partial", 1))
        self.assertEqual(summary["opened"], [list(acceptance.HEALTH_READS)])
        self.assertEqual((summary["lease_violations"], summary["canary_leaks"]), (0, 0))
        self.assertNotIn(NETWORK_KEY, json.dumps(summary))

    async def test_an_unavailable_lease_fails_before_any_send(self):
        self.runtime = LeaseRuntime(available=())
        with self.assertRaisesRegex(AssertionError, "health_lease_unavailable"):
            await self.step()
        self.assertEqual((self.core.received, self.runtime.finished, self.runtime.released), ([], [], []))

    async def test_a_route_wider_than_the_lease_fails_before_acquiring(self):
        wider = (*acceptance.HEALTH_LEASE, "core.non_device_registry_read")
        with patch.object(acceptance, "static_tool_requirements", return_value=wider), \
                self.assertRaisesRegex(AssertionError, "health_lease_mismatch"):
            await self.step()
        self.assertEqual((self.runtime.acquired, self.core.received), ([], []))

    async def test_an_extra_read_opened_but_never_sent_fails(self):
        # Inside the lease and never sent, but not the declared set.
        extra = (*acceptance.core_contracts.RADIO_READS, "search_related")
        with patch.dict(native_service.RADIO_READS, {"thread": extra}), \
                self.assertRaisesRegex(AssertionError, "health_opened_reads"):
            await self.step()
        self.assertEqual(self.core.received[0], "system_health/info")

    async def test_a_send_outside_the_declared_reads_fails(self):
        # Engineering's own session sending an undeclared command is recorded and refused.
        class Stray(acceptance.CoreReadSession):
            async def thread_datasets(self):
                await self.client.command({"type": "config/entity_registry/list"})
                return await super().thread_datasets()
        self.core.replies["config/entity_registry/list"] = []
        with patch.object(acceptance, "CoreReadSession", Stray), \
                self.assertRaisesRegex(AssertionError, "health_lease_violation .*command_outside_lease"):
            await self.step()
        self.assertIn("config/entity_registry/list", self.core.received)
        self.assertEqual(self.runtime.released, [])
        self.assertEqual(len(self.runtime.finished), 1)  # the lease still closes

    async def test_a_repeated_declared_send_fails(self):
        # Inside the lease and declared, but not the one send per read the step expects.
        class Twice(acceptance.CoreReadSession):
            async def thread_datasets(self):
                await super().thread_datasets()
                return await super().thread_datasets()
        with patch.object(acceptance, "CoreReadSession", Twice), \
                self.assertRaisesRegex(AssertionError, "health_commands_sent"):
            await self.step()
        self.assertEqual(self.core.received.count("thread/list_datasets"), 2)

    async def test_a_dispatch_never_authorized_releases_the_lease(self):
        # No dispatch consumed the lease, so it is released, not finished.
        self.runtime.consume = lambda lease: None
        with self.assertRaisesRegex(AssertionError, "health_tool_failed"):
            await self.step()
        self.assertEqual((self.core.received, self.runtime.finished, self.runtime.released), ([], [], ["lease"]))

    async def test_a_refused_revalidation_sends_nothing_and_finishes_the_commit(self):
        # The lease is consumed once and revalidated on each later dispatch; a
        # refused revalidation stops the step before Core is sent anything.
        refusals = []

        def revalidate(lease, commits):
            refusals.append((lease, commits))
            return False
        self.runtime.revalidate = revalidate
        with self.assertRaisesRegex(AssertionError, "health_tool_failed provider_unavailable"):
            await self.step()
        self.assertEqual(refusals, [("lease", ("commit",))])
        self.assertEqual((self.core.received, self.runtime.finished, self.runtime.released),
                         ([], [("commit",)], []))

    async def test_each_router_window_end_passes(self):
        # core_reads refuses any other end before projection; each kept end passes here.
        for end in sorted(acceptance.ROUTER_WINDOW_ENDS):
            with self.subTest(end=end):
                self.core, self.runtime = RadioCore(), LeaseRuntime()
                self.core.replies["thread/discover_routers"]["end"] = end
                self.assertEqual((await self.step())["router_window_end"], end)

    async def test_a_loaded_otbr_fails_the_lane(self):
        self.core.replies["otbr/info"] = {}
        with self.assertRaisesRegex(AssertionError, "health_otbr_status"):
            await self.step()

    async def test_a_refused_router_browse_fails_the_lane(self):
        self.core.replies["thread/discover_routers"] = HomeAssistantApiError(
            details={"provider_error_code": "unknown_command"})
        with self.assertRaisesRegex(AssertionError, "health_router_window"):
            await self.step()

    async def test_a_leaked_canary_fails_the_lane(self):
        # Any canary found in the reply fails the lane; a returned field stands in for one.
        self.canaries = (*self.canaries, "Synthetic Model")
        with self.assertRaisesRegex(AssertionError, "health_canary_leak"):
            await self.step()

    async def test_a_failed_tool_reply_fails_the_lane(self):
        self.core.replies["system_health/info"] = HomeAssistantApiError()
        with self.assertRaisesRegex(AssertionError, "health_tool_failed"):
            await self.step()

    def test_lease_violations_names_each_escape(self):
        lease = acceptance.HEALTH_LEASE
        self.assertEqual(acceptance.lease_violations(lease, [acceptance.HEALTH_READS], ["otbr/info"]), [])
        self.assertEqual(acceptance.lease_violations(lease, [("system_health",)], ["otbr/info"]),
                         [("command_outside_lease", "otbr/info")])
        self.assertEqual(acceptance.lease_violations(lease, [("no_such_read",)], []),
                         [("undeclared_reads", ["no_such_read"])])
        self.assertEqual(acceptance.lease_violations(lease, [("entity_registry",)], ["config/entity_registry/list"]),
                         [("read_outside_lease", "core.non_device_registry_read"),
                          ("command_outside_lease", "config/entity_registry/list")])
        self.assertEqual(acceptance.lease_violations(lease, [], [None]), [("command_outside_lease", None)])


class EntryRadioStep(unittest.IsolatedAsyncioTestCase):
    """HAMCP-675 A3: the lane's Z-Wave and Zigbee step (architect ruling on
    Raise 1, option (a)) on synthetic data; never Core evidence."""

    RADIOS = {"zwave": ("zwave_js", "zwave_js/network_status"), "zigbee": ("zha", "zha/devices")}

    def setUp(self):
        self.core, self.runtime = RadioCore(), LeaseRuntime()
        self.configured = SimpleNamespace(ha_token=RADIO_TOKEN, access_secret=RADIO_SECRET,
                                          upstream_dashboard_mcp_url="", websocket_url="ws://127.0.0.1:9/ws")
        self.canaries = (NETWORK_KEY, RADIO_TOKEN, RADIO_SECRET)
        search = patch.multiple(acceptance.native_search.SEARCH, session_factory=None, known_secrets=())
        search.start()
        self.addCleanup(search.stop)

    async def step(self, radio):
        return await acceptance.entry_radio_health(self.configured, self.runtime, self.canaries, radio,
                                                   client=self.core.client)

    def each_radio(self):
        for radio in self.RADIOS:
            with self.subTest(radio=radio):
                self.core, self.runtime = RadioCore(), LeaseRuntime()
                yield radio

    async def test_each_radio_passes_with_only_the_entry_list_sent(self):
        for radio in self.each_radio():
            summary = await self.step(radio)
            commands = ["system_health/info", "config_entries/get"]
            self.assertEqual((self.core.received, summary["commands_sent"]), (commands, commands))
            self.assertEqual(summary["arguments"], {"include_radios": True, "radio": radio})
            self.assertEqual(self.runtime.acquired, [acceptance.HEALTH_LEASE])
            self.assertEqual((self.runtime.finished, self.runtime.released), ([("commit",)], []))
            self.assertEqual(summary["opened"],
                             [["system_health", "config_entries", acceptance.ENTRY_HEALTH_READS[radio]]])
            self.assertEqual((summary["outcome"], summary["entry_id"], summary["network"], summary["complete"]),
                             ("no_integration", None, {"status": "not_read"}, False))
            self.assertEqual((summary["radios_outcome"], summary["network_command_sent"]), ("ok", False))
            self.assertEqual((summary["lease_violations"], summary["canary_leaks"]), (0, 0))

    async def test_another_radio_name_fails_before_any_send(self):
        for radio in ("thread", "matter", "zwave_js"):
            with self.subTest(radio=radio), self.assertRaisesRegex(AssertionError, "entry_health_radio_unknown"):
                await self.step(radio)
        self.assertEqual((self.runtime.acquired, self.core.received), ([], []))

    async def test_an_integration_on_the_lane_fails_the_step(self):
        # One loaded entry: the network command is sent, which this step does not expect.
        for radio in self.each_radio():
            domain, command = self.RADIOS[radio]
            self.core.replies["config_entries/get"].append(lane_entry("01SYNTHLANEENTRY0000000000B", domain))
            with self.assertRaisesRegex(AssertionError, "entry_health_commands_sent"):
                await self.step(radio)
            self.assertEqual(self.core.received[-1], command)

    async def test_an_entry_that_sends_nothing_but_is_not_absent_fails(self):
        # Two entries are ambiguous_entry: nothing more is sent, but it is not no_integration.
        for radio in self.each_radio():
            domain, _command = self.RADIOS[radio]
            self.core.replies["config_entries/get"] += [lane_entry("01SYNTHLANEENTRY0000000000C", domain),
                                                        lane_entry("01SYNTHLANEENTRY0000000000D", domain)]
            with self.assertRaisesRegex(AssertionError, "entry_health_no_integration"):
                await self.step(radio)
            self.assertEqual(self.core.received, ["system_health/info", "config_entries/get"])

    async def test_a_refused_entry_list_fails_the_step(self):
        for radio in self.each_radio():
            self.core.replies["config_entries/get"] = HomeAssistantApiError()
            with self.assertRaisesRegex(AssertionError, "entry_health_no_integration"):
                await self.step(radio)

    async def test_an_extra_read_opened_but_never_sent_fails(self):
        for radio in self.each_radio():
            extra = (*native_service.RADIO_READS[radio], "search_related")
            with patch.dict(native_service.RADIO_READS, {radio: extra}), \
                    self.assertRaisesRegex(AssertionError, "entry_health_opened_reads"):
                await self.step(radio)

    async def test_a_send_outside_the_declared_reads_fails(self):
        class Stray(acceptance.CoreReadSession):
            async def inventory(self, name, *args, **kwargs):
                await self.client.command({"type": "config/entity_registry/list"})
                return await super().inventory(name, *args, **kwargs)
        self.core.replies["config/entity_registry/list"] = []
        with patch.object(acceptance, "CoreReadSession", Stray), \
                self.assertRaisesRegex(AssertionError, "entry_health_lease_violation .*command_outside_lease"):
            await self.step("zwave")
        self.assertEqual(len(self.runtime.finished), 1)  # the lease still closes

    async def test_a_radios_fault_fails_the_step(self):
        with patch.object(native_service.radio_health, "radios_outcome", return_value="partial"), \
                self.assertRaisesRegex(AssertionError, "entry_health_fault"):
            await self.step("zigbee")

    async def test_a_leaked_canary_fails_the_step(self):
        # A returned value stands in for a canary.
        self.canaries = (*self.canaries, "radio-health-v1")
        with self.assertRaisesRegex(AssertionError, "entry_health_canary_leak"):
            await self.step("zwave")

    async def test_a_failed_tool_reply_fails_the_step(self):
        self.core.replies["system_health/info"] = HomeAssistantApiError()
        with self.assertRaisesRegex(AssertionError, "entry_health_tool_failed"):
            await self.step("zigbee")

    async def test_a_refused_revalidation_sends_nothing_and_finishes_the_commit(self):
        # #748/HAMCP747-R1-01, swept to this step: a refused revalidation stops it before any send.
        for radio in self.each_radio():
            refusals = []

            def revalidate(lease, commits):
                refusals.append((lease, commits))
                return False
            self.runtime.revalidate = revalidate
            with self.assertRaisesRegex(AssertionError, "entry_health_tool_failed provider_unavailable"):
                await self.step(radio)
            self.assertEqual(refusals, [("lease", ("commit",))])
            self.assertEqual((self.core.received, self.runtime.finished, self.runtime.released),
                             ([], [("commit",)], []))


if __name__ == "__main__":
    unittest.main()
