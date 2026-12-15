"""HAMCP-231 thread_matter_topology disposable acceptance; never a production entry point.

Called only by core_thread_matter_topology_local after it owns and verifies the
Core container. The real Engineering ThreadMatterTopologyService, TopologyReader
and CoreRuntime are used against exact Core 2026.11.0; no ha-mcp container and
no Matter Server. The two signatures below use a fresh in-memory test key, never
publication keys.

The harness's own raw commands never pass through Engineering. They seed two
synthetic Thread datasets into the disposable store (``thread/add_dataset_tlv``),
take an independent ``thread/list_datasets`` baseline, and confirm that Core
answers ``matter/network_topology`` with ``unknown_command`` while Matter is not
set up. Each dataset's network key and PSKc are random bytes made at run time;
they are canaries, not credentials, and they never leave memory.

Scope: A1 (``thread/list_datasets``) success and the A2 fail-closed case
(``matter`` not set up -> ``matter_not_loaded``). The A2 success lane needs a
Matter Server stub (HAMCP-297) and is not run here, so A2 signing evidence is
incomplete until it runs.

HAMCP-747 (ruling E0 (i)): the registered native ``get_system_health`` tool with
``include_radios=true`` and ``radio="thread"`` also runs here, under its own ``core.basic_websocket_read``
lease, on the same seeded store. Every command it sends is recorded and must be
a read its session declared under that lease. The lane expects the datasets
read to succeed, ``otbr/info`` to be refused as not loaded (no OTBR entry) and
the router browse to succeed; what the browse saw is recorded, not required.
"""
import asyncio
import base64
from collections import Counter
import copy
from datetime import datetime, timezone
import hashlib
import json
import secrets
import struct
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "hass_mcp_engineering_beta"))
# harness_send sits next to this file (HAMCP-363).
if str(ROOT / "scripts") not in sys.path:
    sys.path.insert(0, str(ROOT / "scripts"))
from harness_send import harness_url  # noqa: E402
import aiohttp
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from alarmo_inspection_contract_acceptance import close_disposable_authority
from entity_metadata_contract_acceptance import RAW_COMMAND_REFUSED, RAW_URL_REFUSED, raw_command_listed
from lane_session import lane_session
from prepare_core_release_registry import prepare_candidate, sign_candidate
from ha_mcp_engineering.clients import HomeAssistantRestClient
from ha_mcp_engineering.clients.websocket import HomeAssistantWebSocketClient
from ha_mcp_engineering.ha_core_readmission import CoreRuntime
from ha_mcp_engineering.ha_core_readmission.routes import static_tool_requirements
from ha_mcp_engineering.ha_core_readmission.profiles import CORE_THREAD_MATTER_TOPOLOGY_PROFILES
from ha_mcp_engineering.ha_core_readmission.registry import CoreReleaseRegistry
from ha_mcp_engineering.thread_matter_topology import (
    CORE_REQUIREMENTS, DATASETS, LIST_DATASETS_COMMAND, NETWORK_TOPOLOGY_COMMAND, NEVER_SENT_COMMANDS,
    PAYLOADS, TOPOLOGY, UPSTREAM_ACTIVITY, ThreadMatterTopologyService, TopologyError, TopologyReader,
    normalize_identifier, validate_arguments)
from ha_mcp_engineering.request_context import begin_request, end_request
from ha_mcp_engineering.search import core_contracts
from ha_mcp_engineering.search.core_reads import CoreReadSession
from ha_mcp_engineering.signed_registry import canonical_json
from ha_mcp_engineering.tools import search as native_search
from ha_mcp_engineering.tools.native_reads import registered_system_health_tool

from core_lane_proof import transition
from core_registry_contract_lane import signed_reference_lane
import lane_failure_diagnostics as diagnostics

CAPABILITY = "core.thread_matter_topology_read"
REFERENCE_KEYS = ("capability_id", "profile_id", "profile_version", "adapter_id", "contract_fingerprint")
CALLER = "hamcp231-disposable-admin"
HARNESS_FRAME_BYTES = 1024 * 1024
THREAD_READY_SECONDS = 300
ADD_DATASET_COMMAND = "thread/add_dataset_tlv"
CLEAN_SOURCE = "hamcp231-lane"
# The harness's own socket: this lane's disposable Core, which its runner publishes on
# loopback port 18124 only, and exactly the commands the lane sends on it. A listed
# ``str`` is any non-empty string; every other value is the literal shown.
RAW_CORE_URL = "ws://127.0.0.1:18124/api/websocket"
RAW_COMMANDS = (
    {"type": LIST_DATASETS_COMMAND},
    {"type": ADD_DATASET_COMMAND, "source": str, "tlv": str},
    {"type": NETWORK_TOPOLOGY_COMMAND, "refresh": False},
)
INVALID_ARGUMENTS = ({"refresh": False}, {"refresh": True}, {"sections": []}, {"sections": ["otbr"]},
                     {"sections": [TOPOLOGY, TOPOLOGY]}, {"device_id": "synthetic"}, {"sections": "datasets"})
# HAMCP-747 (E0 (i)): the native radio read this lane runs, its lease and the reads it may open.
HEALTH_TOOL = "get_system_health"
# radio="thread" names the radio this lane step covers, so a later radio in the
# same tool (A2 Matter) is neither read here nor needed by this lane.
HEALTH_ARGUMENTS = {"include_radios": True, "radio": "thread"}
HEALTH_LEASE = ("core.basic_websocket_read",)
HEALTH_READS = ("system_health", *core_contracts.RADIO_READS)
# HAMCP-747 A2 (R2): the Matter step, run by the A2 lane on the HAMCP-297 stub.
MATTER_HEALTH_ARGUMENTS = {"include_radios": True, "radio": "matter"}
MATTER_HEALTH_READS = ("system_health", "matter_topology")
MATTER_HEALTH_STATUSES = ("ok", "read_error", "schema_below_13")
# HAMCP-675 A3 (architect ruling on Raise 1, option (a)): the Z-Wave and
# Zigbee radios, each named alone, and the network read each may open. The
# lane has neither integration, so only config_entries/get may be sent; the
# network commands are not exercised here (HAMCP-778).
ENTRY_HEALTH_READS = {"zwave": "zwave_network_status", "zigbee": "zha_devices"}
HEALTH_CALLER = "hamcp747-disposable-admin"
RADIO_PARTS = ("datasets", "otbr", "border_routers")
ROUTER_WINDOW_ENDS = frozenset({"window", "quiet", "cap"})  # clients/websocket.py read_thread_routers
ITEM_KEYS = frozenset({"dataset_id", "extended_pan_id", "pan_id", "channel", "preferred", "created",
                       "preferred_border_agent_ref", "preferred_extended_address_ref", "network_name", "source"})


def reference():
    profile, = (item for item in CORE_THREAD_MATTER_TOPOLOGY_PROFILES if item.capability_id == CAPABILITY)
    value = profile.to_mapping()
    return {key: value[key] for key in REFERENCE_KEYS}


def tlv(tag, data):
    return struct.pack("!BB", tag, len(data)) + data


def synthetic_dataset(name, channel):
    """A complete operational dataset with random identity and canary credentials."""
    ext_pan_id, network_key, pskc = secrets.token_bytes(8), secrets.token_bytes(16), secrets.token_bytes(16)
    pan_id = secrets.randbelow(0xFFFE).to_bytes(2, "big")  # never 0xFFFF (broadcast)
    encoded = b"".join((
        tlv(0, b"\x00" + channel.to_bytes(2, "big")),  # channel page 0
        tlv(1, pan_id),
        tlv(2, ext_pan_id),
        tlv(3, name.encode()),
        tlv(4, pskc),
        tlv(5, network_key),
        tlv(7, b"\xfd" + secrets.token_bytes(7)),  # mesh-local prefix
        tlv(14, struct.pack("!Q", 1 << 16)),  # active timestamp: 1 s, not authoritative
    ))
    return {"name": name, "channel": channel, "pan_id": pan_id.hex(), "extended_pan_id": ext_pan_id.hex(),
            "tlv": encoded.hex(), "canaries": (network_key.hex(), pskc.hex(), encoded.hex())}


def leaks(value, canaries):
    text = json.dumps(value, ensure_ascii=False)
    return [index for index, canary in enumerate(canaries)
            if canary and (canary.lower() in text.lower() or canary.upper() in text.upper())]


class ObservedReader(TopologyReader):
    """The real reader; records only what it admitted and wrote."""

    def __init__(self, settings):
        super().__init__(settings)
        self.reads, self.admitted, self.sent = 0, [], []

    async def read(self, *, sections, core_version, authorize, on_dispatch=lambda _c: None,
                   on_sent=lambda _c: None):
        self.reads += 1

        def dispatch(command):
            on_dispatch(command)
            self.admitted.append(command)

        def sent(command):
            on_sent(command)
            self.sent.append(command)
        return await super().read(sections=sections, core_version=core_version, authorize=authorize,
                                  on_dispatch=dispatch, on_sent=sent)


class RawCore:
    """Harness-side authenticated WebSocket; one command per connection.

    Only the class's ``core_url`` is dialled, on the shared lane session, which
    refuses a redirect, and only one of the class's listed commands is sent.
    Anything else is refused with a fixed code before a session exists.
    """

    core_url = RAW_CORE_URL
    commands = RAW_COMMANDS

    def __init__(self, configured):
        url = configured.websocket_url
        if type(url) is not str or url != type(self).core_url:
            raise ValueError(RAW_URL_REFUSED)
        self.token = configured.ha_token

    async def command(self, payload):
        if not raw_command_listed(payload, type(self).commands):
            raise ValueError(RAW_COMMAND_REFUSED)
        # Copied in the same step as the check, before anything is awaited: the
        # frame sent is the command that was checked. The target is read then
        # too, so a class with no Core to name refuses before a session exists.
        checked = copy.deepcopy(payload)
        target = harness_url(type(self).core_url)
        timeout = aiohttp.ClientTimeout(total=60)
        async with lane_session(timeout=timeout) as session:
            async with session.ws_connect(target, max_msg_size=HARNESS_FRAME_BYTES) as ws:
                assert (await ws.receive_json())["type"] == "auth_required"
                await ws.send_json({"type": "auth", "access_token": self.token})
                assert (await ws.receive_json())["type"] == "auth_ok"
                await ws.send_json({"id": 1, **checked})
                reply = await ws.receive_json()
                assert reply.get("type") == "result" and reply.get("id") == 1
                return reply


class RecordingWebSocket:
    """Engineering's own WebSocket client, recording the Core command of each
    read it is asked for before the client sends it. Only the entry points a
    ``CoreReadSession`` uses for these reads exist here."""

    def __init__(self, client, sent):
        self.client, self.sent = client, sent

    async def command(self, payload):
        self.sent.append(payload.get("type") if type(payload) is dict else None)
        return await self.client.command(payload)

    async def read_system_health(self):
        self.sent.append(core_contracts.READS["system_health"].command)
        return await self.client.read_system_health()

    async def read_thread_routers(self):
        self.sent.append(core_contracts.READS["thread_routers"].command)
        return await self.client.read_thread_routers()

    async def read_matter_topology(self):
        self.sent.append(core_contracts.READS["matter_topology"].command)
        return await self.client.read_matter_topology()

    async def read_zwave_network_status(self, entry_id):
        self.sent.append(core_contracts.READS["zwave_network_status"].command)
        return await self.client.read_zwave_network_status(entry_id)

    async def read_zha_devices(self):
        self.sent.append(core_contracts.READS["zha_devices"].command)
        return await self.client.read_zha_devices()


def lease_violations(lease, opened, sent):
    """Each way the recorded reads leave the lease; empty when inside (E0 (i))."""
    found, declared = [], set()
    for reads in opened:
        unknown = sorted(set(reads) - set(core_contracts.READS))
        if unknown:
            found.append(("undeclared_reads", unknown))
            continue
        declared |= set(reads)
        found.extend(("read_outside_lease", requirement)
                     for requirement in sorted(core_contracts.requirements_for(reads)) if requirement not in lease)
    allowed = {core_contracts.READS[name].command for name in declared
               if core_contracts.READS[name].requirement in lease}
    found.extend(("command_outside_lease", command) for command in sent if command not in allowed)
    return found


async def _health_call(configured, runtime, arguments, client, request_id):
    """Run the registered get_system_health tool once with ``arguments``,
    composed as ``application.py`` composes it, under the static route's own
    lease (acquired before the tool, consumed on the first dispatch,
    revalidated on each later one and closed with the request)."""
    lease = tuple(static_tool_requirements(HEALTH_TOOL, dict(arguments)))
    assert lease == HEALTH_LEASE, "health_lease_mismatch"
    opened, sent = [], []

    def session(reads):
        opened.append(tuple(reads))
        return CoreReadSession(HomeAssistantRestClient(configured), RecordingWebSocket(client(configured), sent),
                               runtime, reads)
    native_search.SEARCH.configure(configured, session_factory=session)
    authority = runtime.acquire(lease)
    assert authority is not None, "health_lease_unavailable"
    commits = None

    def authorize():
        nonlocal commits
        if commits is not None:
            return runtime.revalidate(authority, commits)
        commits = runtime.consume(authority)
        return commits is not None
    telemetry, token = begin_request(request_id)
    telemetry.caller_id = HEALTH_CALLER
    telemetry.core_dispatch_authorizer = authorize
    try:
        reply = json.loads(await registered_system_health_tool().run(dict(arguments)))
    finally:
        telemetry.core_dispatch_authorizer = lambda: False
        if commits is not None:
            assert runtime.finish(commits)
        else:
            runtime.release(authority)
        end_request(token)
    return lease, opened, sent, reply


@diagnostics.checked("operation", "operation_dispatch")
async def radio_health(configured, runtime, canaries, *, client=HomeAssistantWebSocketClient):
    """Run the registered get_system_health tool with include_radios=true and
    radio="thread" once (``_health_call``)."""
    lease, opened, sent, reply = await _health_call(configured, runtime, HEALTH_ARGUMENTS, client,
                                                    "hamcp747-radio-health")
    assert reply.get("success") is True, f"health_tool_failed {reply.get('error_code')}"
    data = reply["data"]
    assert (reply["metadata"]["completeness"], data["completeness"]) == ("partial", "partial")
    violations = lease_violations(lease, opened, sent)
    assert violations == [], f"health_lease_violation {violations}"
    assert opened == [HEALTH_READS], "health_opened_reads"
    assert sent == [core_contracts.READS[name].command for name in HEALTH_READS], "health_commands_sent"
    radios = data["radios"]
    assert (radios["schema"], radios["requested"]) == ("radio-health-v1", ["thread"])
    thread = radios["thread"]
    # The seeded store: both datasets, the marked one's source withheld as text.
    datasets = thread["datasets"]
    assert datasets["status"] == "ok" and datasets["total"] == 2 and datasets["truncated"] is False
    assert sorted(item["network_name"] for item in datasets["items"]) == ["HAMCP-231-A", "HAMCP-231-B"]
    # No OTBR entry on the lane: Core refuses otbr/info before acting.
    assert thread["otbr"] == {"status": "integration_not_loaded"}, "health_otbr_status"
    routers = thread["border_routers"]
    assert routers["status"] == "ok" and routers["window"]["end"] in ROUTER_WINDOW_ENDS, "health_router_window"
    assert (routers["coverage"], routers["discovery"]) == ("routers_seen_in_window", "mdns_browse")
    assert thread["withheld_text_count"] == 1 and "text_withheld" in thread["completeness"]
    assert (thread["outcome"], radios["outcome"]) == ("partial", "partial")
    assert "radios_partial" in data["partial_reasons"]
    # Core refused otbr/info before acting, so only two reads count as activity.
    assert thread["upstream_activity"] == ["dataset_store_read", "mdns_browse"]
    assert data["withheld_sections"] == [{"section": "radio_networks", "domains": ["matter", "zha", "zwave_js"],
                                          "reason": "opt_in_include_radios",
                                          "detail": "Thread, Matter, Z-Wave and Zigbee health: include_radios=true"}]
    assert leaks(reply, canaries) == [], "health_canary_leak"
    return {"tool": HEALTH_TOOL, "arguments": dict(HEALTH_ARGUMENTS), "lease": list(lease),
            "opened": [list(reads) for reads in opened], "commands_sent": sent, "lease_violations": 0,
            "parts": {name: thread[name]["status"] for name in RADIO_PARTS},
            "datasets_total": datasets["total"], "routers_seen": routers["total"],
            "router_window_end": routers["window"]["end"], "thread_outcome": thread["outcome"],
            "radios_outcome": radios["outcome"], "withheld_text_count": thread["withheld_text_count"],
            "canary_leaks": 0}


@diagnostics.checked("operation", "operation_dispatch")
async def entry_radio_health(configured, runtime, canaries, radio, *, client=HomeAssistantWebSocketClient):
    """Run the registered get_system_health tool with include_radios=true and
    ``radio`` ("zwave" or "zigbee") once (``_health_call``). The lane has no
    zwave_js or zha config entry, so the radio is ``no_integration``: Core's
    config entry list is the only radio command sent, and the network read
    the radio would open is never sent."""
    assert radio in ENTRY_HEALTH_READS, "entry_health_radio_unknown"
    arguments = {"include_radios": True, "radio": radio}
    lease, opened, sent, reply = await _health_call(configured, runtime, arguments, client,
                                                    f"hamcp675-{radio}-health")
    assert reply.get("success") is True, f"entry_health_tool_failed {reply.get('error_code')}"
    data = reply["data"]
    violations = lease_violations(lease, opened, sent)
    assert violations == [], f"entry_health_lease_violation {violations}"
    assert opened == [("system_health", "config_entries", ENTRY_HEALTH_READS[radio])], "entry_health_opened_reads"
    assert sent == [core_contracts.READS[name].command for name in ("system_health", "config_entries")], \
        "entry_health_commands_sent"
    radios = data["radios"]
    assert (radios["schema"], radios["requested"]) == ("radio-health-v1", [radio])
    section = radios[radio]
    assert (section["outcome"], section["network"], section["upstream_activity"]) == (
        "no_integration", {"status": "not_read"}, []), "entry_health_no_integration"
    # An absent integration is not a fault.
    assert radios["outcome"] == "ok" and "radios_partial" not in data["partial_reasons"], "entry_health_fault"
    assert leaks(reply, canaries) == [], "entry_health_canary_leak"
    return {"tool": HEALTH_TOOL, "arguments": arguments, "lease": list(lease),
            "opened": [list(reads) for reads in opened], "commands_sent": sent, "lease_violations": 0,
            "outcome": section["outcome"], "entry_id": section["entry_id"], "network": section["network"],
            "complete": section["complete"], "radios_outcome": radios["outcome"],
            "network_command_sent": False, "canary_leaks": 0}


def matter_partitions(upstream):
    """Thread node groups over the raw reply's Thread links, computed apart
    from ``radio_health``: a link joins two Thread nodes unless both state
    different extended PAN ids. Group sizes, largest first."""
    thread = {node["id"]: node for node in upstream["nodes"] if node.get("network_type") == "thread"}
    neighbours = {reference: set() for reference in thread}
    for link in upstream["connections"]:
        ends = [thread.get(link.get("source")), thread.get(link.get("target"))]
        if link.get("network") != "thread" or None in ends:
            continue
        pans = {normalize_identifier(node["ext_pan_id"]).lower() for node in ends if node.get("ext_pan_id")}
        if len(pans) < 2:
            neighbours[ends[0]["id"]].add(ends[1]["id"])
            neighbours[ends[1]["id"]].add(ends[0]["id"])
    sizes, seen = [], set()
    for reference in thread:
        if reference in seen:
            continue
        group, todo = set(), [reference]
        while todo:
            current = todo.pop()
            if current not in group:
                group.add(current)
                todo.extend(neighbours[current] - group)
        seen |= group
        sizes.append(len(group))
    return sorted(sizes, reverse=True)


@diagnostics.checked("operation", "operation_dispatch")
async def matter_health(configured, runtime, canaries, *, upstream, expected, status,
                        client=HomeAssistantWebSocketClient):
    """HAMCP-747 A2 (R2): get_system_health with include_radios=true and
    radio="matter" once, on the A2 lane's Core and Matter Server stub, under
    the same lease as ``radio_health``. ``status`` is the topology part the
    stub's mode makes: ``ok`` (checked against the raw ``upstream`` reply),
    ``read_error`` (the stub's ``topology_error``) or ``schema_below_13``
    (a server reporting schema 12; Core refuses before calling it)."""
    assert status in MATTER_HEALTH_STATUSES, "matter_health_status_unknown"
    lease, opened, sent, reply = await _health_call(configured, runtime, MATTER_HEALTH_ARGUMENTS, client,
                                                    "hamcp747-matter-health")
    assert reply.get("success") is True, f"matter_health_tool_failed {reply.get('error_code')}"
    data = reply["data"]
    violations = lease_violations(lease, opened, sent)
    assert violations == [], f"matter_health_lease_violation {violations}"
    assert opened == [MATTER_HEALTH_READS], "matter_health_opened_reads"
    assert sent == [core_contracts.READS[name].command for name in MATTER_HEALTH_READS], "matter_health_commands_sent"
    radios = data["radios"]
    assert (radios["schema"], radios["requested"]) == ("radio-health-v1", ["matter"])
    matter = radios["matter"]
    assert data["withheld_sections"] == [{"section": "radio_networks", "domains": ["thread", "zha", "zwave_js"],
                                          "reason": "opt_in_include_radios",
                                          "detail": "Thread, Matter, Z-Wave and Zigbee health: include_radios=true"}]
    summary = {"tool": HEALTH_TOOL, "arguments": dict(MATTER_HEALTH_ARGUMENTS), "lease": list(lease),
               "opened": [list(reads) for reads in opened], "commands_sent": sent, "lease_violations": 0,
               "topology_status": matter["topology"]["status"], "matter_outcome": matter["outcome"],
               "radios_outcome": radios["outcome"]}
    if status == "ok":
        topology = matter["topology"]
        assert topology["status"] == "ok", "matter_health_topology_status"
        nodes, links = topology["nodes"], topology["links"]
        resolved = [link for link in upstream["connections"]
                    if {link["source"], link["target"]} <= {node["id"] for node in upstream["nodes"]}]
        assert (nodes["total"], nodes["summarized"]) == (len(upstream["nodes"]), expected["nodes"]), \
            "matter_health_node_counts"
        assert (links["total"], links["summarized"], links["unresolved"]) == (
            expected["connections"], len(resolved), expected["dropped_unresolved"]), "matter_health_link_counts"
        assert len(resolved) + expected["dropped_unresolved"] == len(upstream["connections"])
        assert nodes["by_kind"] == dict(Counter(node["kind"] for node in upstream["nodes"])), "matter_health_kinds"
        assert set(expected["required_kinds"]) <= set(nodes["by_kind"])
        assert nodes["by_network_type"] == dict(Counter(node.get("network_type") or "unset" for node in upstream["nodes"]))
        availability = Counter({True: "available", False: "unavailable"}.get(node.get("available"), "unknown")
                               for node in upstream["nodes"])
        assert nodes["availability"] == {key: availability[key] for key in ("available", "unavailable", "unknown")}
        partitions = topology["partitions"]
        assert (partitions["basis"], partitions["method"], partitions["caveat"]) == (
            "derived_from_links", "connected_thread_links", "not_thread_partition_ids"), "matter_health_partitions"
        assert [item["nodes"] for item in partitions["items"]] == matter_partitions(upstream), \
            "matter_health_partition_sizes"
        assert partitions["truncated"] is False
        assert "links_unresolved" in matter["completeness"], "matter_health_completeness"
        assert matter["upstream_activity"] == list(UPSTREAM_ACTIVITY[TOPOLOGY])
        summary.update(nodes=nodes["total"], links=links["total"], links_unresolved=links["unresolved"],
                       partitions=[item["nodes"] for item in partitions["items"]],
                       completeness=list(matter["completeness"]))
    else:
        assert matter["topology"] == {"status": status}, "matter_health_topology_status"
        assert matter["outcome"] == status and matter["upstream_activity"] == []
        assert radios["outcome"] == ("partial" if status == "read_error" else "ok"), "matter_health_radios_outcome"
        assert ("radios_partial" in data["partial_reasons"]) is (status == "read_error")
    assert leaks(reply, canaries) == [], "matter_health_canary_leak"
    return {**summary, "canary_leaks": 0}


@signed_reference_lane
@diagnostics.checked("helper_setup", "helper_contract")
async def run(configured, entry, directory, *, mode):
    """Run only thread_matter_topology; caller owns startup, identity and teardown proof."""
    # The caller names the mode; nothing here reads the environment to choose one.
    if mode not in ("local", "ci"):
        raise ValueError("lane_mode_unknown")
    key = Ed25519PrivateKey.generate()
    now = datetime.now(timezone.utc)
    evidence = b"Disposable thread-matter-topology test authority; not registry publication authority"
    if mode == "ci":
        # D3 rules 1-3: the authenticated baseline minus exactly this group, then its compiled profile.
        old, _ = transition(entry, "thread_matter_topology", [reference()])
    else:
        old = entry["capabilities"]
        assert len(old) == 32 and CAPABILITY not in {p["capability_id"] for p in old}
    runtimes = []
    raw = RawCore(configured)
    clean = synthetic_dataset("HAMCP-231-A", 15)
    marked = synthetic_dataset("HAMCP-231-B", 25)
    # The second dataset's free-text source carries its own network key: a
    # secret-shaped value in a kept text field must be withheld, never echoed.
    marked_source = "hamcp231 " + marked["canaries"][0]
    canaries = (*clean["canaries"], *marked["canaries"], configured.ha_token, configured.access_secret)

    @diagnostics.checked("helper_setup", "authority_setup")
    async def authority(refs, name):
        test_entry = {**entry, "capabilities": refs, "evidence_sha256": hashlib.sha256(evidence).hexdigest()}
        candidate = canonical_json(prepare_candidate(entry=test_entry, evidence=evidence, previous=None,
                                                      public_key=key.public_key(), now=now))
        payload = sign_candidate(candidate, expected_sha256=hashlib.sha256(candidate).hexdigest(),
                                 previous=None, key=key, now=now)

        async def fetch(_url, _maximum):
            return payload
        registry = CoreReleaseRegistry(enabled=True, public_key=base64.b64encode(
            key.public_key().public_bytes_raw()).decode(), fetcher=fetch, cache_path=directory / (name + ".json"))
        assert await registry.refresh()
        runtime = CoreRuntime()
        runtimes.append(runtime)
        runtime.configure(configured, release_registry=registry)
        await runtime.reconcile_once("startup")
        assert runtime.current_observation.version == entry["version"]
        return runtime

    def compose(runtime):
        # The production composition (ThreadMatterTopologyRuntime.configure).
        reader = ObservedReader(configured)
        return ThreadMatterTopologyService(reader, runtime, known_secrets=(
            configured.access_secret, configured.ha_token)), reader

    async def routed(runtime, service, arguments, caller=CALLER):
        """Mirror the MCP route: Core acquisition before the application.

        The tool is not registered yet (pending wiring), so the route's static
        requirement is the module's own CORE_REQUIREMENTS, with no target.
        """
        telemetry, token = begin_request("hamcp231-thread-matter-route")
        telemetry.caller_id = caller
        commits = None
        lease = None
        try:
            lease = runtime.acquire(CORE_REQUIREMENTS)
            if lease is None:
                return None

            def authorize():
                nonlocal commits
                if commits is not None:
                    return runtime.revalidate(lease, commits)
                commits = runtime.consume(lease)
                return commits is not None
            telemetry.core_dispatch_authorizer = authorize
            return await service.topology(validate_arguments(dict(arguments)))
        finally:
            if lease is not None:
                telemetry.core_dispatch_authorizer = lambda: False
                if commits is not None:
                    assert runtime.finish(commits)
                else:
                    runtime.release(lease)
            end_request(token)

    async def refused(call):
        try:
            await call
        except TopologyError as exc:
            return exc
        raise AssertionError("expected a Thread/Matter topology refusal")

    @diagnostics.checked("core_boot", "runtime_ready")
    async def thread_ready():
        # thread registers its commands in async_setup; wait for that bounded.
        for _ in range(THREAD_READY_SECONDS // 5):
            reply = await raw.command({"type": LIST_DATASETS_COMMAND})
            if reply.get("success") is True:
                assert reply["result"] == {"datasets": []}, "Disposable Thread store was not fresh"
                return
            assert reply["error"]["code"] == "unknown_command"
            await asyncio.sleep(5)
        raise RuntimeError("Disposable Thread integration did not register its commands")

    @diagnostics.checked("helper_setup", "provider_setup")
    async def seed():
        for dataset, source in ((clean, CLEAN_SOURCE), (marked, marked_source)):
            reply = await raw.command({"type": ADD_DATASET_COMMAND, "source": source, "tlv": dataset["tlv"]})
            assert reply["success"] is True and reply["result"] == {"result": "stored"}

    @diagnostics.checked("readback", "state_readback")
    async def raw_datasets():
        reply = await raw.command({"type": LIST_DATASETS_COMMAND})
        assert reply["success"] is True and type(reply["result"].get("datasets")) is list
        return reply["result"]["datasets"]

    def check_datasets(section, baseline):
        assert section["status"] == "ok" and section["total"] == len(baseline) == 2
        assert section["truncated"] is False and section["upstream_activity"] == ["cached_graph"]
        assert all(set(item) == ITEM_KEYS for item in section["items"])
        assert [item["dataset_id"] for item in section["items"]] == [r["dataset_id"] for r in baseline]
        by_name = {}
        for item, record in zip(section["items"], baseline):
            # PAN IDs, channel and network name are kept raw by design (section 5.1.2).
            assert item["extended_pan_id"] == record["extended_pan_id"].lower()
            assert item["pan_id"] == record["pan_id"].lower() and item["channel"] == record["channel"]
            assert item["preferred"] is record["preferred"]
            assert item["preferred_border_agent_ref"] is None and item["preferred_extended_address_ref"] is None
            by_name[record["network_name"]] = (item, record)
        for dataset in (clean, marked):
            item, record = by_name[dataset["name"]]
            assert item["network_name"] == dataset["name"]
            assert (item["extended_pan_id"], item["pan_id"], item["channel"]) == (
                dataset["extended_pan_id"], dataset["pan_id"], dataset["channel"])
        assert by_name[clean["name"]][0]["source"] == CLEAN_SOURCE
        assert by_name[marked["name"]][1]["source"] == marked_source  # the raw store does hold it
        assert by_name[marked["name"]][0]["source"] is None  # withheld in the projection

    def check_topology(section):
        assert section == {"status": "matter_not_loaded", "upstream_activity": ["cached_graph",
                                                                                 "may_start_br_discovery"]}

    try:
        await thread_ready()
        await seed()
        baseline = await raw_datasets()
        with diagnostics.check("readback", "state_readback"):
            # Matter is not set up: Core itself answers unknown_command.
            matter = await raw.command(dict(PAYLOADS[TOPOLOGY]))
            assert matter["success"] is False and matter["error"]["code"] == "unknown_command"
        assert dict(PAYLOADS[TOPOLOGY]) == {"type": NETWORK_TOPOLOGY_COMMAND, "refresh": False}
        assert dict(PAYLOADS[DATASETS]) == {"type": LIST_DATASETS_COMMAND}

        with diagnostics.check("operation", "negative_controls"):
            # Predecessor seq-17 shape (32 refs): the route refuses before the
            # application, and the service itself refuses with zero reads.
            before = await authority(old, "predecessor")
            assert not before.route_status((CAPABILITY,))["available"]
            withheld, withheld_reader = compose(before)
            assert await routed(before, withheld, {}) is None
            telemetry, token = begin_request("hamcp231-thread-matter-direct")
            telemetry.caller_id = CALLER
            try:
                exc = await refused(withheld.topology(validate_arguments({})))
            finally:
                end_request(token)
            assert exc.reason == "authority_unavailable"
            assert withheld_reader.reads == 0 and withheld_reader.sent == []

        after = await authority(old + [reference()], "extended")
        assert after.route_status((CAPABILITY,))["available"]
        service, reader = compose(after)
        with diagnostics.check("operation", "operation_dispatch"):
            both = await routed(after, service, {})
            assert both is not None and both["sections"] == [DATASETS, TOPOLOGY]
            assert both["commands_sent"] == 2
            assert reader.reads == 1 and reader.admitted == reader.sent == [
                LIST_DATASETS_COMMAND, NETWORK_TOPOLOGY_COMMAND]
            only_datasets = await routed(after, service, {"sections": [DATASETS]})
            assert only_datasets["sections"] == [DATASETS] and only_datasets["commands_sent"] == 1
            only_topology = await routed(after, service, {"sections": [TOPOLOGY]})
            assert only_topology["sections"] == [TOPOLOGY] and only_topology["commands_sent"] == 1
            assert reader.sent == [LIST_DATASETS_COMMAND, NETWORK_TOPOLOGY_COMMAND,
                                   LIST_DATASETS_COMMAND, NETWORK_TOPOLOGY_COMMAND]
        with diagnostics.check("readback", "value_assertions"):
            later = await raw_datasets()
            assert later == baseline  # the reads changed nothing in the store
            for result in (both, only_datasets):
                check_datasets(result[DATASETS], baseline)
                assert result["withheld_identifier_field_count"] == 1
            for result in (both, only_topology):
                check_topology(result[TOPOLOGY])
            assert both["completeness"] == "partial"
            assert both["partial_reasons"] == ["section_unavailable", "sanitized_text"]
            assert only_datasets["partial_reasons"] == ["sanitized_text"]
            assert only_topology["partial_reasons"] == ["section_unavailable"]
            assert only_topology["withheld_identifier_field_count"] == 0
            for result in (both, only_datasets, only_topology):
                assert result["identifier_policy"] == "opaque_per_response_v1"
                assert result["sanitization_failed_closed"] is False
                assert leaks(result, canaries) == []
            assert not set(reader.sent) & set(NEVER_SENT_COMMANDS)
            assert ADD_DATASET_COMMAND not in reader.sent

        with diagnostics.check("operation", "negative_controls"):
            # Anonymous caller: refused before any read.
            count = reader.reads
            exc = await refused(routed(after, service, {}, caller="anonymous"))
            assert exc.reason == "authority_unavailable" and reader.reads == count
            # Wrong Core identity: refused at auth_ok before any command is admitted.
            direct = ObservedReader(configured)
            exc = await refused(direct.read(sections=(DATASETS, TOPOLOGY), core_version="2026.10.3",
                                            authorize=lambda: None))
            assert exc.reason == "identity_mismatch" and direct.admitted == direct.sent == []
            # Out-of-contract arguments (including any refresh) never reach Core.
            sent = len(reader.sent)
            for arguments in INVALID_ARGUMENTS:
                try:
                    validate_arguments(arguments)
                except TopologyError as exc:
                    assert exc.reason == "invalid_arguments"
                else:
                    raise AssertionError("invalid arguments must refuse")
            assert len(reader.sent) == sent
            assert after.health_snapshot()["fallback_count"] == 0
        # HAMCP-747 (E0 (i)): the native radio read on the same store, under its own lease.
        radios = await radio_health(configured, after, canaries)
        # HAMCP-675 A3: Z-Wave and Zigbee, each alone, on the same runtime.
        entry_radios = {radio: await entry_radio_health(configured, after, canaries, radio)
                        for radio in ENTRY_HEALTH_READS}
        with diagnostics.check("readback", "value_assertions"):
            assert await raw_datasets() == baseline  # the radio reads changed nothing either
            assert after.health_snapshot()["fallback_count"] == 0
        return {"result": "PASS", "group": "thread_matter_topology", "profile": reference(),
                "authority_transition": [len(old), len(old) + 1], "predecessor_reads": 0,
                "scope": {"a1_list_datasets": "success", "a2_network_topology": "matter_not_loaded_only",
                          "a2_success_lane": "not_run_pending_matter_server_stub",
                          "a3_entry_radios": "no_integration_only_network_commands_not_exercised"},
                "seeded_datasets": len(baseline),
                "topology": {"sections": both["sections"], "completeness": both["completeness"],
                             "partial_reasons": both["partial_reasons"],
                             "datasets_status": both[DATASETS]["status"],
                             "topology_status": both[TOPOLOGY]["status"],
                             "withheld_identifier_field_count": both["withheld_identifier_field_count"],
                             "commands_sent": both["commands_sent"]},
                "pan_ids_kept": True, "canary_leaks": 0, "canaries_checked": len(canaries),
                "raw_matter_reply": "unknown_command", "topology_refresh": False,
                "commands_sent": list(reader.sent),
                "refusals": {"predecessor": "authority_unavailable", "anonymous": "authority_unavailable",
                             "wrong_core_version": "identity_mismatch",
                             "invalid_arguments": len(INVALID_ARGUMENTS),
                             "matter_not_set_up": "matter_not_loaded"},
                "radio_health": radios, "entry_radio_health": entry_radios,
                "fallback_count": 0, "production_authority": False}
    finally:
        with diagnostics.check("cleanup", "service_close"):
            for runtime in runtimes:
                await close_disposable_authority(runtime)
