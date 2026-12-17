"""HAMCP-778 radio stub lane acceptance; never a production entry point.

Called only by core_radio_stub_lane_local after it owns and verifies the Core
and the two stub containers. Core's real ``zwave_js`` integration is set up
against the zwave-js-server stub and its real ``zha`` integration against the
ZiGate radio stub; both stubs are committed test-only fixtures pinned by
SHA-256 in docs/evidence/hamcp778/lane/r1-stub-expectations.json.

The registered native ``get_system_health`` tool then runs once with
``include_radios=true`` and ``radio="zwave"`` and once with ``radio="zigbee"``,
each under its own ``core.basic_websocket_read`` lease (``_health_call``, as
the A1 lane runs it). Each run must open exactly the radio's reads, send
``system_health/info``, ``config_entries/get`` and the radio's network read
(``zwave_js/network_status`` or ``zha/devices``), parse the success shape into
the pinned network, and copy no stub canary. The zwave stub's record must show exactly one
``controller.get_state`` and no other command between a mark taken just before
the zwave health call and a read just after it (R772-04): that read is the
health call's own network read, not Core's setup.

The ZiGate record is weaker evidence. Its ``0x0009`` (get network state) is
ZHA's startup load of the stored network, not a read caused by ``zha/devices``,
which ZHA answers from its own device registry. The ZiGate record shows only
that ZHA loaded an existing network from the stub and formed none.
"""
import json
import re

from thread_matter_topology_contract_acceptance import (
    ENTRY_HEALTH_READS, HEALTH_LEASE, _health_call, lease_violations, leaks, reference)
from alarmo_inspection_contract_acceptance import close_disposable_authority
from thread_matter_topology_a2_acceptance import disposable_authority
from ha_mcp_engineering.clients.websocket import HomeAssistantWebSocketClient
from ha_mcp_engineering.search import core_contracts
from ha_mcp_engineering.tools import search as native_search

from core_registry_contract_lane import signed_reference_lane
import lane_failure_diagnostics as diagnostics

__all__ = ("ENTRY_HEALTH_READS", "HEALTH_LEASE", "native_search")

EXPECTATIONS_MODEL = "hamcp778-r1-stub-expectations-v1"
RADIOS = ("zwave", "zigbee")
SHA256 = re.compile(r"[0-9a-f]{64}")
MIN_CANARIES = 5
# radio_health._RADIO_ACTIVITY: what each radio's section reports it read.
ACTIVITY = {"zwave": ["controller_state_read"], "zigbee": ["device_list_read"]}
# The stub command that is each radio's network read.
NETWORK_READ = {"zwave": "controller.get_state", "zigbee": "0x0009"}
# ZiGate erase, start network, set extended PAN id, set channel mask: any one formed a network.
FORMING = frozenset({"0x0012", "0x0024", "0x0020", "0x0021"})


class ExpectationsPending(Exception):
    pass


def ready_expectations(spec):
    """The stub contract; refuses unless every pin is present."""
    if spec.get("model") != EXPECTATIONS_MODEL:
        raise ExpectationsPending("r1_expectations_model_mismatch")
    stubs = spec.get("stubs") or {}
    if spec.get("status") != "ready" or type(stubs) is not dict or set(stubs) != set(RADIOS):
        raise ExpectationsPending("r1_stub_pending")
    for stub in stubs.values():
        files = stub.get("files") if type(stub) is dict else None
        if (type(stub) is not dict or type(stub.get("committed_dir")) is not str or not stub["committed_dir"]
                or type(files) is not dict or set(files) != {"stub.py"}
                or not all(type(d) is str and SHA256.fullmatch(d) for d in files.values())):
            raise ExpectationsPending("r1_stub_pending")
    canaries = spec.get("canaries")
    if (type(canaries) is not list or len(canaries) < MIN_CANARIES
            or any(type(c) is not str or len(c) < 6 for c in canaries)):
        raise ExpectationsPending("r1_canaries_pending")
    expected, seed = spec.get("expected"), spec.get("seed")
    if (type(expected) is not dict or set(expected) != set(RADIOS)
            or any(type(expected[r]) is not dict or type(expected[r].get("network")) is not dict for r in RADIOS)
            or type(seed) is not dict or type(seed.get("zigbee_devices")) is not list):
        raise ExpectationsPending("r1_expectations_incomplete")
    return spec


@diagnostics.checked("operation", "operation_dispatch")
async def stub_radio_health(configured, runtime, canaries, radio, expected, *,
                            client=HomeAssistantWebSocketClient):
    """Run get_system_health with include_radios=true and ``radio`` once
    (``_health_call``) against the radio's stub-backed integration."""
    assert radio in ENTRY_HEALTH_READS, "stub_health_radio_unknown"
    arguments = {"include_radios": True, "radio": radio}
    lease, opened, sent, reply = await _health_call(configured, runtime, arguments, client,
                                                    f"hamcp778-{radio}-health")
    assert reply.get("success") is True, f"stub_health_tool_failed {reply.get('error_code')}"
    data = reply["data"]
    violations = lease_violations(lease, opened, sent)
    assert violations == [], f"stub_health_lease_violation {violations}"
    reads = ("system_health", "config_entries", ENTRY_HEALTH_READS[radio])
    assert (opened, sent) == ([reads], [core_contracts.READS[name].command for name in reads]), \
        "stub_health_opened_or_sent"
    radios = data["radios"]
    assert (radios["schema"], radios["requested"]) == ("radio-health-v1", [radio]), "stub_health_schema"
    section = radios[radio]
    assert ((section["outcome"], section["complete"], section["completeness"], section["withheld_text_count"])
            == ("ok", True, [], 0) and radios["outcome"] == "ok"
            and "radios_partial" not in data["partial_reasons"]), "stub_health_outcome"
    assert (section["network"] == expected["network"]
            and section["upstream_activity"] == expected.get("upstream_activity", ACTIVITY[radio])), \
        "stub_health_network"
    assert leaks(reply, canaries) == [], "stub_health_canary_leak"
    return {"arguments": arguments, "lease": list(lease), "opened": [list(r) for r in opened],
            "commands_sent": sent, "outcome": section["outcome"], "radios_outcome": radios["outcome"],
            "network": section["network"], "entry_id": section["entry_id"], "lease_violations": 0,
            "canary_leaks": 0}


def stub_commands(lines):
    """The commands in a stub's jsonl record, in order, and the dropped-frame count."""
    commands, dropped = [], 0
    for line in lines:
        if not line.strip():
            continue
        value = json.loads(line)
        if value.get("kind") == "command":
            commands.append(value["command"])
        elif value.get("kind") == "dropped":
            dropped += 1
    return commands, dropped


def check_stub_record(lines, radio):
    """A stub's jsonl record: the network read reached it; for ZiGate, no
    network was formed. Returns the counts kept in the receipt."""
    commands, dropped = stub_commands(lines)
    reads = commands.count(NETWORK_READ[radio])
    assert reads >= 1, "stub_record_network_read_missing"
    summary = {"commands": len(commands), "distinct_commands": sorted(set(commands)), "network_reads": reads,
               "dropped": dropped}
    if radio == "zigbee":
        formed = sorted(FORMING & set(commands))
        assert formed == [], f"stub_record_network_formed {formed}"
        summary["forming_commands"] = 0
    return summary


@signed_reference_lane
@diagnostics.checked("helper_setup", "helper_contract")
async def run(configured, entry, directory, *, mode, expectations, read_stub_records):
    """Both radios; the caller owns startup, the integrations, identity and teardown proof.

    ``read_stub_records()`` returns ``{radio: jsonl lines}`` from the stubs'
    record files on the host, never via Engineering.
    """
    # The caller names the mode; nothing here reads the environment to choose one.
    if mode not in ("local", "ci"):
        raise ValueError("lane_mode_unknown")
    canaries = (*expectations["canaries"], configured.ha_token, configured.access_secret)
    runtime = await disposable_authority(configured, entry, entry["capabilities"], directory / "r1-registry.json")
    try:
        with diagnostics.check("helper_setup", "authority_setup"):
            assert runtime.route_status(HEALTH_LEASE)["available"], "stub_health_lease_unavailable"
        health, window = {}, None
        for radio in RADIOS:
            if radio == "zwave":
                # The stub writes each command before it replies, so a read after
                # the call returns sees every command the call caused.
                mark = len(stub_commands(read_stub_records()["zwave"])[0])
            health[radio] = await stub_radio_health(configured, runtime, canaries, radio,
                                                    expectations["expected"][radio])
            if radio == "zwave":
                with diagnostics.check("readback", "state_readback"):
                    window = stub_commands(read_stub_records()["zwave"])[0][mark:]
                    assert window == [NETWORK_READ["zwave"]], f"stub_record_call_window zwave {window}"
    finally:
        with diagnostics.check("cleanup", "service_close"):
            await close_disposable_authority(runtime)
    with diagnostics.check("readback", "state_readback"):
        records = read_stub_records()
        stub_records = {radio: check_stub_record(records[radio], radio) for radio in RADIOS}
        stub_records["zwave"]["call_window"] = window
    return {"result": "PASS", "group": "thread_matter_topology", "scenario": "radio_stub",
            "profile": reference(), "radio_health": health, "stub_records": stub_records,
            "canaries_checked": len(canaries), "canary_leaks": 0}
