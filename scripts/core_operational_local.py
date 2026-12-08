"""Standalone disposable-Core proof for the HAMCP-644 native operational paths.

One cached exact Core image, one disposable container on loopback, no pull,
no ha-mcp, no GitHub access, no publication. It is NOT one of the signed Core
evidence groups: it proves that the native provider's closed WebSocket payloads
work against a real Core (reload of the four reviewed domains, one config-entry
reload, backup create with readback, Home Assistant restart with recovery) and
writes a receipt. Failure is reported, never papered over. Synthetic tokens stay
in memory. The Core runs without a Supervisor, so the backup agent is Core's
``backup.local``.
"""
import argparse
import asyncio
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import re
import secrets
import subprocess
import sys
import time
import traceback

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "hass_mcp_engineering_beta"))

VERSION = "2026.12.0"
IMAGE_ID = "sha256:c9919da0a62f34530d1c640e15c4ec145e86360e22c30d6c55fb59304824f6b6"
PORT = 18123
NAME = "hamcp644-operational-lane"
LABEL = "org.hamcp.operational-lane-run"
CONFIG = """default_config:
homeassistant:
  name: HAMCP disposable operational lane
  time_zone: UTC
http:
  server_port: 8123
automation: []
script: {}
input_boolean:
  hamcp_lane:
    initial: false
input_number:
  hamcp_lane:
    min: 10
    max: 30
    step: 0.5
    initial: 20
"""
RESTART_DEADLINE_SECONDS = 240
BACKUP_DEADLINE_SECONDS = 180


class Refusal(Exception):
    pass


def docker(*args, check=True, timeout=180):
    result = subprocess.run(
        ["docker", *args], cwd=ROOT, capture_output=True, timeout=timeout
    )
    if check and result.returncode:
        # Never echo Docker output: it could carry paths or environment text.
        raise Refusal("host_command_failed")
    return result


def start_core(run_dir, run_id, memory):
    inspected = json.loads(docker("image", "inspect", IMAGE_ID).stdout)[0]
    if inspected["Config"]["Labels"].get("io.hass.version") != VERSION:
        raise Refusal("cached_image_is_not_the_expected_core")
    config = run_dir / "config"
    config.mkdir(mode=0o700)
    (config / "configuration.yaml").write_text(CONFIG)
    docker(
        "run", "--detach", "--pull", "never", "--name", NAME,
        "--label", f"{LABEL}={run_id}", "--memory", memory,
        "--publish", f"127.0.0.1:{PORT}:8123",
        "--security-opt", "no-new-privileges",
        "--mount", f"type=bind,source={config},target=/config", IMAGE_ID,
    )


def remove_core():
    docker("rm", "--force", "--volumes", NAME, check=False)


def id_case(value):
    text = str(value)
    if text == text.lower():
        return "lower"
    return "upper" if text == text.upper() else "mixed"


# Engineering's own runtime is not running in this lane; the restart check
# compares Core's identity and the lane's stand-in snapshot against itself.
HEALTHY_RUNTIME = {
    "server_version": "lane", "build_sha": "lane", "registered_tool_count": 0,
    "engineering_tool_count": 0, "delegated_tool_count": 0,
    "governance_storage_status": "healthy", "governance_plan_count": 0,
    "audit_storage_status": "healthy", "audit_write_failures": 0,
    "dependency_index_state": "valid", "dependency_prewarm_state": "complete",
    "upstream_admission_status": "admitted_exact",
    "upstream_catalog_fingerprint": "lane", "fallback_count": 0,
}


class Receipt:
    def __init__(self):
        self.checks = []

    def record(self, name, passed, **detail):
        self.checks.append({"check": name, "passed": bool(passed), **detail})
        print(("PASS " if passed else "FAIL ") + name, flush=True)

    @property
    def passed(self):
        return bool(self.checks) and all(c["passed"] for c in self.checks)


def noop_before_dispatch():
    return None


async def wait_until(probe, seconds, interval=2.0):
    deadline = time.monotonic() + seconds
    last = None
    while time.monotonic() < deadline:
        last = await probe()
        if last is not None:
            return last
        await asyncio.sleep(interval)
    return None


async def exercise(receipt, harness):
    from ha_mcp_engineering.clients import HomeAssistantRestClient
    from ha_mcp_engineering.clients.websocket import HomeAssistantWebSocketClient
    from ha_mcp_engineering.governance.operational import (
        BackupAdministrationGateway,
    )
    from ha_mcp_engineering.governance.operational_lifecycle import (
        LifecycleGatewayError,
        OperationalLifecycleGateway,
    )
    from ha_mcp_engineering.governance.runtime import GovernanceRuntime
    from ha_mcp_engineering.providers.native_operational import (
        NATIVE_RELOAD_DOMAINS,
        NativeOperationalProvider,
    )

    token = await harness.bootstrap_disposable_admin()
    configured = harness.settings(token)
    rest = HomeAssistantRestClient(configured)
    websocket = HomeAssistantWebSocketClient(configured)
    observed = await harness.wait_for_runtime_ready(rest)
    receipt.record(
        "core_version", observed.get("version") == VERSION,
        observed=observed.get("version"),
    )
    native = NativeOperationalProvider(websocket)
    lifecycle = OperationalLifecycleGateway(
        None, rest, websocket,
        configuration_validator=GovernanceRuntime._configuration_validator(
            rest, websocket
        ),
        runtime_snapshot=lambda: dict(HEALTHY_RUNTIME),
        process_instance_id="operational-lane",
        native=native,
    )
    backups = BackupAdministrationGateway(native, websocket)

    # Reload: the four reviewed domains, each planned, sent once, read back.
    for domain in sorted(NATIVE_RELOAD_DOMAINS):
        try:
            await lifecycle.planning_evidence("controlled_reload", domain)
            sent = await lifecycle.dispatch_reload(
                domain, before_dispatch=noop_before_dispatch
            )
            verified = await lifecycle.verify_reload(domain)
            receipt.record(
                f"reload_domain_{domain}",
                sent.provider_response_received
                and verified["status"] == "verified",
                verify_status=verified["status"],
                mismatch_fields=verified["mismatch_fields"],
            )
        except LifecycleGatewayError as exc:
            receipt.record(
                f"reload_domain_{domain}", False, failure_category=exc.category,
                dispatched=exc.dispatched,
            )

    # Config-entry reload: any loaded, enabled, non-ignored entry Core created.
    async def loaded_entries():
        entries = await websocket.command({"type": "config_entries/get"})
        found = [
            item for item in entries
            if item.get("state") == "loaded" and not item.get("disabled_by")
            and item.get("source") != "ignore"
            and item.get("supports_unload") is True
            and re.fullmatch(r"[A-Za-z0-9]{20,40}", str(item.get("entry_id", "")))
        ]
        return (entries, found) if found else None

    # Core sets its default entries up after onboarding; wait, then diagnose.
    settled = await wait_until(loaded_entries, 90, interval=3.0)
    if settled is None:
        inventory = await websocket.command({"type": "config_entries/get"})
        receipt.record(
            "reload_config_entry", False, reason="no_loaded_entry",
            inventory=[
                {"domain": i.get("domain"), "state": i.get("state"),
                 "source": i.get("source"), "supports_unload": i.get("supports_unload"), "id_length": len(str(i.get("entry_id"))),
                 "id_case": id_case(i.get("entry_id"))}
                for i in inventory
            ],
        )
        candidates = []
    else:
        candidates = settled[1]
    if candidates:
        entry = sorted(candidates, key=lambda i: i["domain"])[0]
        entry_id = entry["entry_id"]
        try:
            await lifecycle.planning_evidence("controlled_reload", entry_id)
            sent = await lifecycle.dispatch_reload(
                entry_id, before_dispatch=noop_before_dispatch
            )
            verified = None
            for _ in range(30):
                verified = await lifecycle.verify_reload(entry_id)
                if verified["status"] != "pending":
                    break
                await asyncio.sleep(2)
            receipt.record(
                "reload_config_entry",
                sent.provider_response_received
                and verified["status"] == "verified",
                integration_domain=entry["domain"],
                id_case=id_case(entry_id),
                supports_unload=entry.get("supports_unload"),
                candidates=sorted({c["domain"] for c in candidates}),
                verify_status=verified["status"],
                mismatch_fields=verified["mismatch_fields"],
            )
        except LifecycleGatewayError as exc:
            receipt.record(
                "reload_config_entry", False, failure_category=exc.category,
                dispatched=exc.dispatched,
            )

    # A fresh Core has no default backup password; the frontend's onboarding
    # sets one for a real household. The lane stands in for that with a
    # synthetic in-memory value; Engineering still neither accepts nor invents one.
    before = await websocket.command({"type": "backup/config/info"})
    configured_before = bool(
        (((before or {}).get("config") or {}).get("create_backup") or {}).get(
            "password"
        )
    )
    await websocket.command(
        {"type": "backup/config/update",
         "create_backup": {"password": secrets.token_urlsafe(24)}}
    )
    receipt.record(
        "backup_password_fixture", True,
        default_password_set_by_fresh_core=configured_before,
    )
    await exercise_backup(receipt, backups)
    await exercise_restart(receipt, lifecycle, LifecycleGatewayError, rest)


async def exercise_backup(receipt, backups):
    from ha_mcp_engineering.governance.operational import OperationalGatewayError

    name = "hamcp644-lane-backup"
    try:
        planned = await backups.planning_evidence()
        started = datetime.now(timezone.utc).isoformat()
        created = await backups.create_full_backup(
            name, before_dispatch=noop_before_dispatch
        )
    except OperationalGatewayError as exc:
        receipt.record(
            "backup_create", False, failure_category=exc.category,
            dispatched=exc.dispatched,
        )
        return
    receipt.record("backup_create_dispatched", bool(created.operation_id))
    baseline = list(planned["baseline"]["backup_ids"])

    async def probe():
        result = await backups.verify_full_backup(
            requested_name=name, baseline_ids=baseline,
            apply_started_at=started, backup_id=created.backup_id,
            operation_id=created.operation_id,
        )
        return result if result["status"] != "pending" else None

    try:
        verified = await wait_until(probe, BACKUP_DEADLINE_SECONDS)
    except OperationalGatewayError as exc:
        receipt.record("backup_verify", False, failure_category=exc.category)
        return
    receipt.record(
        "backup_verify", verified is not None and verified["status"] == "verified",
        status=None if verified is None else verified["status"],
        mismatch_fields=None if verified is None else verified["mismatch_fields"],
    )


async def exercise_restart(receipt, lifecycle, gateway_error, rest):
    try:
        planned = await lifecycle.planning_evidence(
            "restart_home_assistant", "home_assistant"
        )
    except gateway_error as exc:
        receipt.record("restart_plan", False, failure_category=exc.category)
        return
    baseline = planned["baseline"]
    deadline = datetime.now(timezone.utc) + timedelta(
        seconds=RESTART_DEADLINE_SECONDS
    )
    dispatch_category = None
    sent_at = datetime.now(timezone.utc)
    try:
        await lifecycle.dispatch_home_assistant_restart(
            before_dispatch=noop_before_dispatch
        )
        confirmed = True
    except gateway_error as exc:
        # A restart may drop the socket before Core answers; the plan then
        # relies on observed disruption, never on a second send.
        dispatch_category = exc.category
        confirmed = False
        if not exc.dispatched:
            receipt.record("restart_dispatch", False, failure_category=exc.category)
            return
    receipt.record(
        "restart_dispatch", True, response_received=confirmed,
        dispatch_category=dispatch_category,
    )
    outage_seen = False
    stop = time.monotonic() + RESTART_DEADLINE_SECONDS
    verified = None
    while time.monotonic() < stop:
        verified = await lifecycle.verify_home_assistant_restart(
            baseline=baseline,
            restart_dispatch_confirmed=confirmed,
            authoritative_outage_observed=outage_seen,
            outage_observation_window_open=datetime.now(timezone.utc) < deadline,
            outage_observation_deadline=deadline.isoformat(),
        )
        evidence = verified.get("evidence") or {}
        outage_seen = outage_seen or evidence.get("outage_observed") is True
        if verified["status"] != "pending":
            break
        await asyncio.sleep(3)
    receipt.record(
        "restart_verify",
        verified is not None and verified["status"] == "verified",
        status=None if verified is None else verified["status"],
        outage_observed=outage_seen,
        mismatch_fields=None if verified is None else verified["mismatch_fields"],
    )
    await measure_start_evidence(receipt, rest, sent_at)


async def measure_start_evidence(receipt, rest, sent_at):
    """Feasibility measurement (not a product check): can a read after the
    reconnect show a Home Assistant start time later than the send time?"""
    from ha_mcp_engineering.clients.paths import rest_path

    observed = {"sent_at": sent_at.isoformat()}
    try:
        start = (sent_at - timedelta(seconds=10)).isoformat()
        end = (datetime.now(timezone.utc) + timedelta(seconds=60)).isoformat()
        entries = await rest.request(
            "GET",
            rest_path("/logbook/{}", start, kinds=("timestamp",),
                      query=[("end_time", end)]),
        )
        ha_entries = [
            {"when": e.get("when"), "domain": e.get("domain"),
             "message": e.get("message"), "name": e.get("name"),
             "has_entity_id": bool(e.get("entity_id"))}
            for e in (entries if isinstance(entries, list) else [])
            if e.get("domain") == "homeassistant"
        ]
        observed["logbook_homeassistant_entries"] = ha_entries
    except Exception as exc:  # measurement only; record the class
        observed["logbook_error"] = type(exc).__name__
    try:
        zone = await rest.request("GET", rest_path("/states/{}", "zone.home", kinds=("entity_id",)))
        observed["zone_home_last_changed"] = zone.get("last_changed")
        observed["zone_home_last_updated"] = zone.get("last_updated")
    except Exception as exc:
        observed["zone_error"] = type(exc).__name__
    started_after = [
        e for e in observed.get("logbook_homeassistant_entries", [])
        if "start" in str(e.get("message", "")).lower()
        and str(e.get("when", "")) > sent_at.isoformat()
    ]
    receipt.record(
        "restart_start_evidence_measurement", bool(started_after), **observed
    )


def main(argv=None):
    if not __debug__:
        raise Refusal("assertions_required")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--run-dir", type=Path, required=True)
    parser.add_argument("--memory", default="2g")
    args = parser.parse_args(argv)
    if not re.fullmatch(r"[1-9][0-9]*[mg]", args.memory):
        raise Refusal("explicit_positive_container_memory_required")
    run_dir = args.run_dir.resolve()
    if not run_dir.is_relative_to(ROOT / ".artifacts"):
        raise Refusal("run_dir_must_be_under_worktree_artifacts")
    run_dir.mkdir(parents=True)
    os.environ["REAL_HA_URL"] = f"http://127.0.0.1:{PORT}"
    os.environ["REAL_HA_EXPECTED_VERSION"] = VERSION
    os.environ["HA_CONTRACT_CONTAINER"] = NAME
    run_id = f"{int(time.time())}"
    receipt = Receipt()
    remove_core()  # only our own fixed name; a missing container is fine
    try:
        start_core(run_dir, run_id, args.memory)
        import real_ha_contract_tests as harness
        asyncio.run(exercise(receipt, harness))
    except Exception as exc:  # noqa: BLE001 - the receipt names class and frames only
        frames = [
            f"{Path(f.filename).name}:{f.lineno}:{f.name}"
            for f in traceback.extract_tb(exc.__traceback__)
        ]
        receipt.record(
            "lane_error", False, error_class=type(exc).__name__, frames=frames[-8:]
        )
    finally:
        remove_core()
    result = {
        "version": VERSION, "image_id": IMAGE_ID, "passed": receipt.passed,
        "checks": receipt.checks,
        "finished_at": datetime.now(timezone.utc).isoformat(),
    }
    (run_dir / "operational_lane.json").write_text(
        json.dumps(result, indent=2, sort_keys=True)
    )
    print("RESULT", "PASSED" if receipt.passed else "FAILED", flush=True)
    return 0 if receipt.passed else 1


if __name__ == "__main__":
    raise SystemExit(main())
