"""Committed, cached-image radio stub lane for HAMCP-778 and HAMCP-800.

Same closed posture as the A2 lane (core_thread_matter_topology_a2_local):
cached exact images only, no pulls, no GitHub, no publication or production
authority, a clean committed checkout, a new run directory under .artifacts/,
failure WITHHELD and cleanup read back. The lane network is an ``--internal``
bridge: no container has egress and no port is published; the host-side
harness reaches Core by container address on that bridge, and Core's lack of
egress is probed and recorded.

Two test-only stubs run from the Core image under ``python3 -I``: the
zwave-js-server stub and the ZiGate radio stub. Their committed directories
are the default; ``--zwave-stub-dir`` and ``--zigate-stub-dir`` may instead
name an extracted copy under .artifacts/. Either way the exact file set and
every SHA-256 in docs/evidence/hamcp778/lane/r1-stub-expectations.json must
match before any container starts, and each stub is mounted read-only.

Before Core starts, its zigbee.db is seeded with the pinned synthetic devices
by zigpy's own database code in the Core image, with no network. Core's real
``zwave_js`` and ``zha`` integrations are then set up through the disposable
Core's own config flows pointing at the stubs, and get_system_health reads
each radio (radio_stub_acceptance).
"""
import argparse
import asyncio
from dataclasses import replace
import json
import os
from pathlib import Path
import re
import signal
import subprocess
import sys
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import core_thread_matter_topology_local as a1
from core_thread_matter_topology_local import Refusal, command, host, inspect_owned, resources, sha256, utc
import lane_failure_diagnostics as diagnostics
from core_release_evidence import canonical, read_json

EXPECTATIONS = ROOT / "docs/evidence/hamcp778/lane/r1-stub-expectations.json"
LANE = "ha-2026-11-0-radio-stub"
CORE = "beta25-real-ha-" + LANE
ZWAVE_STUB = CORE + "-zwave-stub"
ZIGATE_STUB = CORE + "-zigate-stub"
SEED = CORE + "-zigbee-seed"
ZWAVE_ALIAS, ZWAVE_PORT = "zwave-stub", 3000
ZIGATE_ALIAS, ZIGATE_PORT = "zigate-stub", 9999
NETWORK = "beta-rc2-contract-" + LANE
CORE_PORT = 8123
NETWORK_ID = re.compile(r"[0-9a-f]{64}")
ADMIN_TARGET_REFUSED = "lane_admin_target_refused"
STUB_MEMORY = "256m"
RECEIPT = "radio_stub.json"
RECORDS = {"zwave": "zwave-js-server.jsonl", "zigbee": "zigate.jsonl"}
NETWORK_POSTURE = {"driver": "bridge", "internal": True, "egress_allowed": False, "published_ports": False,
                   "host_access": "container_address_on_internal_bridge",
                   "egress_required_by_capability": False}
EGRESS_PROBE = a1.core_lane_host.EGRESS_PROBE
ZWAVE_URL = f"ws://{ZWAVE_ALIAS}:{ZWAVE_PORT}"
ZIGATE_PATH = f"socket://{ZIGATE_ALIAS}:{ZIGATE_PORT}"
# zha application/const.py RadioType.zigate, the same in Core 2026.11.0 and 2026.12.x.
ZIGATE_RADIO = "ZiGate = ZiGate Zigbee radios: PiZiGate, ZiGate USB-TTL, ZiGate WiFi"
# The ZHA config flow, step by step: (result type, input). Any other step refuses;
# so does any step seen twice (an error re-shows its form).
ZHA_STEPS = {
    "choose_serial_port": ("form", {"path": ZIGATE_PATH}),
    # Only when ZHA's detection did not recognise the stub.
    "manual_pick_radio_type": ("form", {"radio_type": ZIGATE_RADIO}),
    "manual_port_config": ("form", {"path": ZIGATE_PATH, "baudrate": 115200, "flow_control": "none"}),
    # ZiGate is not a recommended radio, so ZHA asks once to continue.
    "verify_radio": ("form", {}),
    # Never the recommended strategy: that forms a new network.
    "choose_setup_strategy": ("menu", {"next_step_id": "setup_strategy_advanced"}),
    "choose_formation_strategy": ("menu", {"next_step_id": "reuse_settings"}),
}
# Seeds /out/zigbee.db: zigpy's own appdb through the ZiGate application, which
# never opens its device. End devices on battery, last seen now, so ZHA reads
# them available and never polls them.
SEED_CODE = """\
import asyncio, sys, time
import zigpy.device, zigpy.endpoint, zigpy.types as t
from zigpy.zdo import types as zdo_t
from zigpy_zigate.zigbee.application import ControllerApplication
NODE = bytes.fromhex("02408078075252000000520000")
async def seed(path, ieees):
    app = ControllerApplication({"device": {"path": "socket://seed-only:1"}, "database_path": path})
    await app._load_db()
    for index, text in enumerate(ieees):
        device = app.add_device(t.EUI64.convert(text), t.NWK(0x7782 + index))
        device.node_desc, _ = zdo_t.NodeDescriptor.deserialize(NODE)
        endpoint = device.add_endpoint(1)
        endpoint.profile_id, endpoint.device_type = 260, 0x0302
        for cluster in (0x0000, 0x0001, 0x0402):
            endpoint.add_input_cluster(cluster)
        endpoint.status = zigpy.endpoint.Status.ZDO_INIT
        device.status = zigpy.device.Status.ENDPOINTS_INIT
        device.last_seen = time.time()
        app.device_initialized(device)
    await app._dblistener.shutdown()
asyncio.run(seed(sys.argv[1], sys.argv[2:]))
"""


def expectations():
    from radio_stub_acceptance import ExpectationsPending, ready_expectations
    try:
        return ready_expectations(read_json(EXPECTATIONS))
    except ExpectationsPending as exc:
        raise Refusal(str(exc)) from None


def verify_stub(directory, stub):
    """The exact pinned file set; every file's SHA-256; nothing extra."""
    directory = Path(directory).absolute()
    committed = (ROOT / stub["committed_dir"]).absolute()
    if directory.resolve() != directory or (directory != committed and ROOT / ".artifacts" not in directory.parents):
        raise Refusal("radio_stub_directory_not_committed_or_task_artifact")
    if not directory.is_dir():
        raise Refusal("radio_stub_missing")
    present = {p.relative_to(directory).as_posix() for p in directory.rglob("*") if p.is_file() or p.is_symlink()}
    if present != set(stub["files"]):
        raise Refusal("radio_stub_file_set_mismatch")
    for name, digest in sorted(stub["files"].items()):
        path = directory / name
        if path.is_symlink() or sha256(path) != digest:
            raise Refusal("radio_stub_hash_mismatch")
    return {"directory": directory.relative_to(ROOT).as_posix(),
            "source": "committed" if directory == committed else "extracted_pinned_commit",
            "files_verified": len(present)}


def created_network(network_id, run_id):
    """The subnet of the network this run created, read from Docker again in this process.

    Only the id ``docker network create`` printed in this run qualifies, and only
    while Docker still reports it under this lane's name and this run's label as
    an internal bridge with exactly one subnet. Any other network refuses.
    """
    if type(network_id) is not str or not NETWORK_ID.fullmatch(network_id):
        raise Refusal("lane_network_not_created_by_run")
    value = command("docker", "network", "inspect", network_id, check=False)
    try:
        found = json.loads(value.stdout) if value.returncode == 0 else None
    except ValueError:
        found = None
    network = found[0] if type(found) is list and len(found) == 1 and type(found[0]) is dict else {}
    if (network.get("Id") != network_id or network.get("Name") != NETWORK
            or (network.get("Labels") or {}).get(a1.LABEL) != run_id):
        raise Refusal("lane_network_not_created_by_run")
    if network.get("Driver") != "bridge" or network.get("Internal") is not True:
        raise Refusal("lane_requires_internal_bridge")
    pools = (network.get("IPAM") or {}).get("Config") or []
    if len(pools) != 1 or type(pools[0]) is not dict or type(pools[0].get("Subnet")) is not str:
        raise Refusal("lane_network_subnet_unreadable")
    return pools[0]["Subnet"]


def address(name, run_id, network_id):
    data = inspect_owned("container", name, run_id) or {}
    networks = data.get("NetworkSettings", {}).get("Networks") or {}
    if set(networks) != {NETWORK} or any((data.get("NetworkSettings", {}).get("Ports") or {}).values()):
        raise Refusal("lane_container_network_unsafe")
    if networks[NETWORK].get("NetworkID") != network_id:
        raise Refusal("lane_container_network_not_created_by_run")
    value = networks[NETWORK].get("IPAddress")
    if not value:
        raise Refusal("lane_container_address_missing")
    return value


def hand_over_core(network_id, run_id):
    """Hand this run's Core to the harness; the only way the harness learns a Core off loopback.

    REAL_HA_URL is never set to it. The network is inspected here, immediately
    before the call, and its subnet goes to the harness with the address; the
    harness refuses any origin that is not a bare http://<IPv4>:8123 inside it.
    """
    subnet = created_network(network_id, run_id)
    target = address(CORE, run_id, network_id)
    import real_ha_contract_tests as harness
    origin = harness.use_internal_lane_core(f"http://{target}:{CORE_PORT}", subnet)
    return origin, {"name": NETWORK, "subnet": subnet, "target_address": target}


class CoreAdmin:
    """Harness-only REST to the disposable Core; never through Engineering.

    One origin only: the Core the harness accepted through use_internal_lane_core,
    checked again at every request, and every destination passes harness_url
    (that origin and a listed route; no query form) before a session exists.
    Every request is on the shared lane session and a redirect is refused. The
    stubs are reached only by Core, never from here.
    """

    def __init__(self, ha_url, token):
        import real_ha_contract_tests as harness
        if type(ha_url) is not str or ha_url != harness.accepted_lane_core():
            raise Refusal(ADMIN_TARGET_REFUSED)
        self.ha_url, self.token = ha_url, token

    async def core(self, method, path, body=None):
        import aiohttp
        import real_ha_contract_tests as harness
        from harness_send import harness_url
        from lane_session import lane_session, refuse_redirect
        if (type(self.ha_url) is not str or self.ha_url != harness.accepted_lane_core()
                or type(path) is not str or not path.startswith("/")):
            raise Refusal(ADMIN_TARGET_REFUSED)
        async with lane_session(timeout=aiohttp.ClientTimeout(total=120)) as session:
            async with session.request(method, harness_url(self.ha_url, path), json=body,
                                       headers={"Authorization": f"Bearer {self.token}"},
                                       allow_redirects=False) as reply:
                refuse_redirect(reply.status)
                assert reply.status < 400, (method, reply.status)
                return await reply.json()

    async def entry(self, domain):
        entries = [item for item in await self.core("GET", "/api/config/config_entries/entry")
                   if item.get("domain") == domain]
        assert len(entries) == 1, f"{domain}_entry_count"
        return entries[0]

    async def wait_loaded(self, domain):
        for _ in range(60):
            if (await self.entry(domain)).get("state") == "loaded":
                return
            await asyncio.sleep(2)
        raise Refusal(f"{domain}_not_loaded_from_stub")

    async def configure_zwave(self):
        """zwave_js's own flow, which off a Supervisor asks only for the server URL."""
        flow = await self.core("POST", "/api/config/config_entries/flow", {"handler": "zwave_js"})
        if (flow.get("type"), flow.get("step_id")) != ("form", "manual"):
            raise Refusal("zwave_js_flow_unexpected_step")
        done = await self.core("POST", f"/api/config/config_entries/flow/{flow['flow_id']}", {"url": ZWAVE_URL})
        if done.get("type") != "create_entry":
            raise Refusal("zwave_js_flow_not_created")
        await self.wait_loaded("zwave_js")
        return {"steps": ["manual"]}

    async def configure_zha(self):
        """ZHA's own flow, driven step by step through ZHA_STEPS to reuse the stub's network."""
        flow = await self.core("POST", "/api/config/config_entries/flow", {"handler": "zha"})
        steps = []
        while flow.get("type") != "create_entry":
            step = flow.get("step_id")
            kind, answer = ZHA_STEPS.get(step, (None, None))
            if kind is None or flow.get("type") != kind or step in steps:
                raise Refusal("zha_flow_unexpected_step")
            if kind == "menu" and answer["next_step_id"] not in (flow.get("menu_options") or ()):
                raise Refusal("zha_flow_option_missing")
            steps.append(step)
            flow = await self.core("POST", f"/api/config/config_entries/flow/{flow['flow_id']}", answer)
        await self.wait_loaded("zha")
        return {"steps": steps}


@diagnostics.checked("helper_setup", "helper_contract")
async def exercise(run_dir, entry, spec, core_image, run_id, core_memory, records, ha_url, *,
                   version=a1.VERSION, mode="local"):
    import real_ha_contract_tests as harness
    if harness.HA_URL != ha_url:
        raise Refusal("harness_core_address_mismatch")
    from radio_stub_acceptance import run
    with diagnostics.check("auth", "bootstrap"):
        token = await harness.bootstrap_disposable_admin()
    configured = replace(harness.settings(token), audit_path=str(run_dir / "audit.jsonl"))
    if configured.upstream_dashboard_mcp_url:
        raise Refusal("upstream_not_expected")
    from ha_mcp_engineering.clients import HomeAssistantRestClient
    with diagnostics.check("core_boot", "runtime_ready"):
        await harness.wait_for_runtime_ready(HomeAssistantRestClient(configured))
    admin = CoreAdmin(configured.ha_url, token)
    with diagnostics.check("helper_setup", "provider_setup"):
        setup = {"zwave": await admin.configure_zwave(), "zigbee": await admin.configure_zha()}
        observed = await admin.core("GET", "/api/config")
    with diagnostics.check("image_verify", "running_identity"):
        if observed.get("version") != version or not {"zwave_js", "zha"} <= set(observed.get("components", [])):
            raise Refusal("running_integration_set_mismatch")
        identities = {}
        for name, memory in ((CORE, core_memory), (ZWAVE_STUB, STUB_MEMORY), (ZIGATE_STUB, STUB_MEMORY)):
            data = inspect_owned("container", name, run_id)
            if data is None or data["Image"] != a1.cached_image(core_image) or data["Config"]["Image"] != core_image:
                raise Refusal("running_image_mismatch")
            if data.get("HostConfig", {}).get("Memory") != host.memory_bytes(memory):
                raise Refusal("running_container_memory_mismatch")
            identities[name] = {"image": core_image, "config_digest": data["Image"],
                                "memory_bytes": data["HostConfig"]["Memory"]}

    def read_stub_records():
        return {radio: path.read_text().splitlines() if path.exists() else [] for radio, path in records.items()}
    result = await run(configured, entry, run_dir, mode=mode, expectations=spec,
                       read_stub_records=read_stub_records)
    return {**result, "integration_setup": setup, "images": identities}


@diagnostics.checked("admission", "preflight")
def _main(argv=None):
    if not __debug__:
        raise Refusal("assertions_required")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--mode", choices=("local", "ci"), required=True)
    parser.add_argument("--pull", choices=("never", "digest"), required=True)
    parser.add_argument("--journal", type=Path, help="local mode only")
    parser.add_argument("--source-archive", type=Path, required=True)
    parser.add_argument("--run-dir", type=Path, required=True)
    parser.add_argument("--core-memory", default=a1.CORE_MEMORY)
    parser.add_argument("--fixture-memory", default=host.FIXTURE_MEMORY)
    parser.add_argument("--zwave-stub-dir", type=Path, default=None,
                        help="extracted copy of the pinned stub under .artifacts/ (default: the committed stub)")
    parser.add_argument("--zigate-stub-dir", type=Path, default=None,
                        help="extracted copy of the pinned stub under .artifacts/ (default: the committed stub)")
    args = parser.parse_args(argv)
    a1.core_lane_host.require_mode_arguments(parser, args)
    for memory in (args.core_memory, args.fixture_memory, STUB_MEMORY):
        host.memory_bytes(memory)
    ci = args.mode == "ci"
    if ci:
        # A1's host: the same verified context, anchor and run commit (HAMCP-443 D2).
        ctx, revision = a1.LANE_HOST.ci_context()
        version = ctx["provenance"]["version"]
    else:
        if os.environ.get("GITHUB_ACTIONS") == "true" or os.environ.get("CORE_EVIDENCE_CONTEXT"):
            raise Refusal("local_only_closed_lane")
        if command("git", "status", "--porcelain", "--untracked-files=normal").stdout.strip():
            raise Refusal("clean_committed_checkout_required")
        revision = command("git", "rev-parse", "HEAD").stdout.decode().strip()
        version = a1.VERSION
    # The stub contract first: pending refuses before any input, image or container.
    spec = expectations()
    stub_dirs = {radio: (given or ROOT / spec["stubs"][radio]["committed_dir"]).absolute()
                 for radio, given in (("zwave", args.zwave_stub_dir), ("zigbee", args.zigate_stub_dir))}
    stub_identity = {radio: verify_stub(stub_dirs[radio], spec["stubs"][radio]) for radio in stub_dirs}
    if ci:
        entry, reference, sources = a1.ci_inputs(ctx, args.source_archive)
        core_image, fixture_image = a1.LANE_HOST.ci_images(ctx, upstream=False)
        a1.LANE_HOST.block_metadata()
    else:
        entry, reference, sources = a1.inputs(args.journal, args.source_archive)
        core_image, fixture_image = a1.images()
        for image in (core_image, fixture_image):
            a1.cached_image(image)
    for kind, names in (("container", (CORE, ZWAVE_STUB, ZIGATE_STUB, SEED)), ("network", (NETWORK,))):
        for name in names:
            if command("docker", kind, "inspect", name, check=False).returncode == 0:
                raise Refusal("disposable_name_already_exists")
    if ci:
        run_dir, admission = a1.LANE_HOST.ci_claim(args.run_dir), None
    else:
        run_dir = args.run_dir.absolute()
        if run_dir.resolve() != run_dir or ROOT / ".artifacts" not in run_dir.parents:
            raise Refusal("new_task_artifact_directory_required")
        run_dir.mkdir(mode=0o700)
        admission = resources.wait_for_admission(run_dir / "resource-admission.json")
        if command("git", "rev-parse", "HEAD").stdout.decode().strip() != revision:
            raise Refusal("checkout_changed_during_admission")
    run_id = uuid4().hex
    owned, record_dir = run_dir / CORE, run_dir / "stub-record"
    owned.mkdir(mode=0o700)
    record_dir.mkdir(mode=0o700)
    (owned / "configuration.yaml").write_text(a1.CONFIG)
    records = {radio: record_dir / name for radio, name in RECORDS.items()}
    os.environ.update(CORE_EVIDENCE_HOST_MODE="actions" if ci else "local", RUNNER_TEMP=str(run_dir),
        HA_CONTRACT_LANE=LANE, HA_FIXTURE_WRITER_IMAGE=fixture_image,
        HA_CONTRACT_CONTAINER=CORE, HA_CONTRACT_NETWORK=NETWORK, REAL_HA_EXPECTED_VERSION=version)
    os.environ.pop("REAL_HA_URL", None)
    for name in ("REAL_HA_UPSTREAM_IMAGE", "REAL_HA_UPSTREAM_VERSION",
                 "REAL_HA_UPSTREAM_CONTAINER", "REAL_HA_UPSTREAM_PORT"):
        os.environ.pop(name, None)
    result = {"model": "core-radio-stub-local-evidence-v1", "group": "thread_matter_topology",
              "scenario": "radio_stub", "result": "WITHHELD", "started_utc": utc(), "source_commit": revision,
              "journal_sha256": a1.JOURNAL_SHA256, "core_version": version,
              "profile_reference": reference, "contract_fingerprint": reference["contract_fingerprint"],
              "expectations_sha256": sha256(EXPECTATIONS), "stub_identity": stub_identity,
              "seeded_zigbee_devices": len(spec["seed"]["zigbee_devices"]),
              **sources, "host_admission": admission,
              "container_memory": {"core": args.core_memory, "stub": STUB_MEMORY, "fixture": args.fixture_memory},
              "network_posture": NETWORK_POSTURE, "mode": "local", "pull": "never", "cleanup": {"clean": False}}
    if ci:
        result.update(a1.LANE_HOST.ci_fields(ctx))

    def interrupted(_signum, _frame):
        raise Refusal("lane_interrupted")
    previous_handler = signal.signal(signal.SIGTERM, interrupted)
    user = f"{os.getuid()}:{os.getgid()}"
    try:
        with diagnostics.check("container_start", "network_create"):
            network_id = command("docker", "network", "create", "--internal", "--driver", "bridge",
                                 "--label", a1.LABEL + "=" + run_id, NETWORK).stdout.decode().strip()
            network = inspect_owned("network", NETWORK, run_id)
            if network is None or network.get("Driver") != "bridge" or network.get("Internal") is not True:
                raise Refusal("lane_requires_internal_bridge")
            created_network(network_id, run_id)
        with diagnostics.check("container_start", "install_fixture"):
            command("docker", "run", "--rm", "--pull", "never", "--name", SEED,
                    "--label", a1.LABEL + "=" + run_id, "--network", "none", "--memory", STUB_MEMORY,
                    "--security-opt", "no-new-privileges", "--user", user,
                    "--mount", f"type=bind,source={owned},target=/out",
                    "--entrypoint", "python3", core_image, "-I", "-c", SEED_CODE, "/out/zigbee.db",
                    *spec["seed"]["zigbee_devices"])
            if not (owned / "zigbee.db").is_file():
                raise Refusal("zigbee_seed_missing")
        for name, alias, radio, port in ((ZWAVE_STUB, ZWAVE_ALIAS, "zwave", ZWAVE_PORT),
                                         (ZIGATE_STUB, ZIGATE_ALIAS, "zigbee", ZIGATE_PORT)):
            with diagnostics.check("container_start", "upstream_start"):
                command("docker", "run", "--detach", "--pull", "never", "--name", name,
                        "--label", a1.LABEL + "=" + run_id, "--network", NETWORK, "--network-alias", alias,
                        "--memory", STUB_MEMORY, "--security-opt", "no-new-privileges", "--user", user,
                        "--mount", f"type=bind,source={stub_dirs[radio]},target=/lane,readonly",
                        "--mount", f"type=bind,source={record_dir},target=/out",
                        "--entrypoint", "python3", core_image, "-I", "/lane/stub.py",
                        "--out", "/out/" + RECORDS[radio], "--port", str(port))
        with diagnostics.check("container_start", "core_start"):
            command("docker", "run", "--detach", "--pull", "never", "--name", CORE,
                    "--label", a1.LABEL + "=" + run_id, "--network", NETWORK, "--memory", args.core_memory,
                    "--security-opt", "no-new-privileges",
                    "--mount", f"type=bind,source={owned},target=/config", core_image)
        with diagnostics.check("container_start", "network_create"):
            ha_url, result["lane_network"] = hand_over_core(network_id, run_id)
            for name in (ZWAVE_STUB, ZIGATE_STUB):
                address(name, run_id, network_id)
            probe = command("docker", "exec", CORE, "python3", "-I", "-c", EGRESS_PROBE).stdout.decode().strip()
            if not probe.startswith("blocked"):
                raise Refusal("lane_core_egress_reachable")
            result["egress_probe"] = {"from": "core", "target": "1.1.1.1:443", "outcome": probe}

        async def bounded():
            async with asyncio.timeout(1800):
                return await exercise(run_dir, entry, spec, core_image, run_id, args.core_memory, records,
                                      ha_url, version=version, mode=args.mode)
        result.update(asyncio.run(bounded()))
        if result.get("profile") != reference:
            raise Refusal("receipt_profile_mismatch")
        if ci:
            # D6a from inside every running container: internal, no host network, no metadata.
            a1.LANE_HOST.d6a_proof(result, (CORE, ZWAVE_STUB, ZIGATE_STUB), NETWORK, run_id, internal=True)
    except BaseException as exc:
        result.update(result="WITHHELD", failure_type=type(exc).__name__, failure=diagnostics.failure(exc))
    finally:
        try:
            for name in (CORE, ZWAVE_STUB, ZIGATE_STUB, SEED):
                with diagnostics.check("cleanup", "container_remove"):
                    if inspect_owned("container", name, run_id) is not None:
                        command("docker", "rm", "-f", name)
            with diagnostics.check("cleanup", "network_remove"):
                if inspect_owned("network", NETWORK, run_id) is not None:
                    command("docker", "network", "rm", NETWORK)
            with diagnostics.check("cleanup", "configuration_remove"):
                host.local_remove(argparse.Namespace(directory=str(owned), memory=args.fixture_memory, owner=run_id),
                                  os.environ, subprocess.run)
            with diagnostics.check("cleanup", "cleanup_absence"):
                assert not owned.exists()
                for name in (CORE, ZWAVE_STUB, ZIGATE_STUB, SEED):
                    assert inspect_owned("container", name, run_id) is None
                assert inspect_owned("network", NETWORK, run_id) is None
            result["cleanup"] = {"clean": True, "containers_absent": True, "network_absent": True,
                                 "configuration_absent": True}
        except BaseException as exc:
            result.update(result="WITHHELD", cleanup={"clean": False, "failure_type": type(exc).__name__,
                                                    "failure": diagnostics.failure(exc)})
        result["ended_utc"] = utc()
        (run_dir / RECEIPT).write_bytes(canonical(result))
        signal.signal(signal.SIGTERM, previous_handler)
    print(json.dumps({key: result[key] for key in ("result", "started_utc", "ended_utc", "cleanup")}))
    return 0 if result["result"] == "PASS" and result["cleanup"]["clean"] else 1


def main(argv=None):
    with diagnostics.lane("thread_matter_topology"):
        return _main(argv)


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except Exception as exc:
        print(json.dumps({"result": "WITHHELD", "failure_type": type(exc).__name__,
                          "failure": diagnostics.failure(exc)}))
        raise SystemExit(1) from None
