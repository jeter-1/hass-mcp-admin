#!/usr/bin/env python3
"""HAMCP-319 section 5.1 case runners for the 91_only lane.

Each subcommand observes a real Engineering container (and, where the case
needs it, the real ha-mcp peer's request log and the synthetic Home Assistant
fixture's counters) and writes exactly one bounded case result through the
lane module's ``case_result``. A result is ``passed`` only when every
assertion for that case was observed; any missing observation, transport
error or unexpected value writes ``failed`` and exits nonzero. No subcommand
ever writes ``skipped``.

HAMCP-897 (release 2.21.0): Engineering no longer uses ha-mcp. The peer stays
only to show that: with either endpoint form still configured, health says
``retired``, no delegated read is listed or served, and the peer's own request
log gets no request from Engineering. The case names keep the words the lane
manifest already uses.

HAMCP-437 (release 2.9.0): the side_by_side lane is retired with the
beta.7 in-place rollback stage and the persisted-data transitions it carried
(HAMCP-405); only the 9.2.0 lane remains.

All traffic is loopback. The only secrets are the synthetic values the lane
workflow already uses.
"""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import re
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any, Callable
from urllib.parse import urlsplit

sys.path.insert(0, str(Path(__file__).resolve().parent))

from harness_send import harness_url  # noqa: E402

from exact_image_admission_lanes import (  # noqa: E402
    CASES,
    DIGEST,
    LaneFailure,
    bounded,
    case_form,
    case_names,
    case_result,
    classify_form,
    require,
    write_json,
)

# HAMCP-371: the strict-full candidate is the reviewed ha-mcp 9.2.0 release;
# since HAMCP-437 it is ci/support-window.yaml ha_mcp.current.
CANDIDATE_VERSION = "9.2.0"
# The peer is launched with MCP_SECRET_PATH set to this value. The 9.1
# full-catalog selector is that whole path followed by /catalog/full; the
# shorter /synthetic-upstream-secret/catalog/full is not served by 9.1.
PEER_SECRET_PATH = "/synthetic-upstream-secret/mcp"
STRICT_FULL_PATH = PEER_SECRET_PATH + "/catalog/full"
PEER_HOSTS = frozenset({"abcdef12-ha-mcp:18086", "127.0.0.1:18086"})
# HAMCP-897: the last delegated read a client could list. It must now be
# neither listed nor callable; its native owner is ``get_blueprint``.
PROBE_TOOL = "ha_get_blueprint"
PROBE_ARGUMENTS = {"domain": "automation"}
HEALTH_TOOL = "get_server_health"
HEALTH_ERROR_FIELDS = ("error", "error_code", "errors")
# HAMCP-897: every ha-mcp block of ``get_server_health`` is exactly this.
RETIRED_HEALTH_BLOCKS = ("upstream_dashboard", "upstream_read_gateway", "delegated_tools")
RETIRED_HEALTH = {"status": "retired"}
# The native owners of the last delegated reads: listed while nothing is delegated.
NATIVE_OWNERS = frozenset({"get_blueprint", "get_system_health", "ha_get_app", "ha_search"})
ALIAS_PREFIX = "ha_mcp__"
# A start-up task that still called ha-mcp would do so shortly after /ready.
QUIET_SECONDS = 15.0
YAML_READER = "ha_config_get_yaml"
YAML_SIBLINGS = ("ha_delete_file", "ha_list_files", "ha_read_file", "ha_write_file")
OPTIONAL_NAMES = (YAML_READER, *YAML_SIBLINGS)
# Josh, 2026-11-07 (ruling 3): the strict case lists the peer's raw strict-full
# catalog and compares every reviewed tool exactly, with exact set equality and
# no duplicates.
REVIEWED_91_CAPTURE = (Path(__file__).resolve().parent.parent / "docs" / "evidence"
                       / "upstream-read-compatibility" / f"ha-mcp-{CANDIDATE_VERSION}.json")
DESCRIPTOR_FIELDS = ("name", "title", "description", "inputSchema", "outputSchema", "annotations", "_meta")
MAX_PEER_CATALOG_PAGES = 32
FIXTURE_READ_KEYS = ("rest_reads", "websocket_reads")
FIXTURE_MUTATION_KEYS = ("http_mutations", "websocket_mutations")
LANE_ENGINEERING_IMAGE = "engineering-admission-lane:test"
ENGINEERING_IMAGES = frozenset({LANE_ENGINEERING_IMAGE})
PEER_CONTAINER = "exact-admission-upstream"
PEER_PORT = 18086
PEER_READY_URL = f"http://127.0.0.1:{PEER_PORT}{PEER_SECRET_PATH}"
FIXTURE_HA_URL = "http://127.0.0.1:18123"
SYNTHETIC_HA_TOKEN = "synthetic-read-gateway-token"
ENGINEERING_OPTIONS = {
    "access_secret": "synthetic-engineering-access-secret",
    "audit_enabled": True,
    "prewarm_enabled": False,
    "rate_limit_per_minute": 600,
    "rate_limit_burst": 100,
    "approval_notification_service": "notify.mobile_app_beta31_fixture",
    "upstream_trust_registry_enabled": False,
}
ENGINEERING_CONTAINER = re.compile(r"engineering-admission-[a-z0-9-]{1,40}")
STARTED_AT = re.compile(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(\.\d{1,9})?Z")
PEER_REQUEST = re.compile(r'"POST (?P<path>/[^ "]*) HTTP/1\.[01]" (?P<status>\d{3})')

EXPECTATIONS = {
    "admitted_strict_91": ("91_only", "91_strict_admission_positive"),
    "catalog_mode_unadmitted_at_startup": ("91_only", "91_legacy_form_refused_before_list"),
}
GATEWAY_CASES = {
    ("91_only", "91_parity_read_gateway_acceptance"): (CANDIDATE_VERSION, "on_wire"),
    ("91_only", "91_filesystem_disabled_variant"): (CANDIDATE_VERSION, "absent"),
}


# --------------------------------------------------------------------------
# Pure checks
# --------------------------------------------------------------------------

def endpoint_problem(url: str, form: str) -> str | None:
    """Return a fixed category when ``url`` is not the exact lane value for ``form``.

    ``strict_full`` must be ``<peer>/synthetic-upstream-secret/mcp/catalog/full``;
    ``legacy`` must be ``<peer>/synthetic-upstream-secret/mcp``. Both must name
    the loopback peer and carry no query, fragment or encoding.
    """

    try:
        parts = urlsplit(url)
    except ValueError:
        return "endpoint_unparseable"
    if parts.scheme != "http" or parts.netloc not in PEER_HOSTS:
        return "endpoint_not_loopback_peer"
    if parts.query or parts.fragment or "%" in parts.path:
        return "endpoint_not_canonical"
    if classify_form(url) != form:
        return "endpoint_form_mismatch"
    expected = STRICT_FULL_PATH if form == "strict_full" else PEER_SECRET_PATH
    if parts.path != expected:
        return "endpoint_path_not_lane_value"
    return None


def fixture_totals(stats: dict[str, Any]) -> dict[str, int]:
    totals = {}
    for key in (*FIXTURE_READ_KEYS, *FIXTURE_MUTATION_KEYS):
        value = stats.get(key)
        require(isinstance(value, dict), "fixture_stats_malformed")
        require(all(isinstance(item, int) for item in value.values()), "fixture_stats_malformed")
        totals[key] = sum(value.values())
    return totals


def parse_peer_requests(log_text: str) -> list[tuple[str, int]]:
    return [(match["path"], int(match["status"])) for match in PEER_REQUEST.finditer(log_text)]


def retired_health_problem(health: dict[str, Any]) -> str | None:
    """Every ha-mcp block must be exactly ``retired``: no state, count or error beside it."""

    for name in RETIRED_HEALTH_BLOCKS:
        if health["data"].get(name) != RETIRED_HEALTH:
            return f"health_{name}_not_retired"
    return None


def health_problem(health: Any) -> str | None:
    """A health observation counts only as a present, successful, error-free ``get_server_health`` result."""

    if not isinstance(health, dict):
        return "health_missing"
    if health.get("success") is not True:
        return "health_not_successful"
    if any(health.get(key) not in (None, "", [], {}) for key in HEALTH_ERROR_FIELDS):
        return "health_reports_error"
    if health.get("operation") != HEALTH_TOOL:
        return "health_operation_unexpected"
    data = health.get("data")
    if not (isinstance(data, dict) and isinstance(data.get("server"), dict)
            and isinstance(data.get("upstream_read_gateway"), dict)):
        return "health_data_missing"
    return None


def engineering_version_problem(health: dict[str, Any], expected: str) -> str | None:
    """Every case runs the lane build at the version the workflow expects."""

    data = health.get("data") if isinstance(health.get("data"), dict) else health
    server = data.get("server") if isinstance(data.get("server"), dict) else {}
    if server.get("version") != expected:
        return "engineering_version_mismatch"
    return None


def engineering_image_problem(container_image: str | None) -> str | None:
    """The observed container must run the lane image, by exact reference."""

    if container_image != LANE_ENGINEERING_IMAGE:
        return "engineering_image_not_case_image"
    return None


def listed_names_problem(names: list[str]) -> str | None:
    """No delegated read is listed, under its name or an alias; the native owners are."""

    if any(name.startswith(ALIAS_PREFIX) for name in names):
        return "delegated_alias_listed"
    if PROBE_TOOL in names:
        return "delegated_read_listed"
    if not NATIVE_OWNERS <= set(names):
        return "native_owner_not_listed"
    return None


def count_problem(value: Any, *, control: Any) -> str | None:
    """``value`` requests from Engineering must be an observed zero.

    ``control`` is a count from the same log that is known to be above zero, so
    an unreadable log or a changed log format cannot pass for silence.
    """

    if type(control) is not int or control < 1:
        return "peer_log_control_missing"
    if type(value) is not int:
        return "peer_requests_not_observed"
    if value != 0:
        return "peer_request_from_engineering"
    return None


def canonical_fingerprint(value: Any) -> str:
    """The runtime's ``schema_fingerprint``: SHA-256 over canonical JSON."""

    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False,
                                     allow_nan=False).encode("utf-8")).hexdigest()


def load_reviewed_91_capture(path: Path = REVIEWED_91_CAPTURE) -> list[dict[str, Any]]:
    capture = json.loads(path.read_text(encoding="utf-8"))
    require(isinstance(capture, dict) and capture.get("server_version") == CANDIDATE_VERSION,
            "reviewed_capture_not_91")
    tools = capture.get("tools")
    require(isinstance(tools, list) and len(tools) == capture.get("tool_count")
            and all(isinstance(tool, dict) and isinstance(tool.get("name"), str) for tool in tools),
            "reviewed_capture_unreadable")
    names = [tool["name"] for tool in tools]
    require(len(set(names)) == len(names) and not set(names) & set(OPTIONAL_NAMES), "reviewed_capture_invalid")
    return tools


def strict_catalog_problem(observed: Any, reviewed: list[dict[str, Any]], *,
                           optional_names: tuple[str, ...]) -> str | None:
    """Exact, order-insensitive comparison of the peer's strict-full catalog with the reviewed capture.

    Every reviewed tool must be advertised exactly once with a descriptor equal
    to the reviewed one on every field (name, title, description, inputSchema,
    outputSchema, annotations, _meta, and no other key). The advertised set
    must equal the reviewed set plus exactly ``optional_names``. Advertised
    order is not compared, and no fingerprint gates: fingerprints are recorded
    as diagnostics only (Josh, 2026-11-07).
    """

    if not isinstance(observed, list) or not all(isinstance(tool, dict) and isinstance(tool.get("name"), str)
                                                  for tool in observed):
        return "peer_catalog_unreadable"
    names = [tool["name"] for tool in observed]
    if len(set(names)) != len(names):
        return "peer_catalog_duplicate_tool"
    by_name = {tool["name"]: tool for tool in reviewed}
    if set(by_name) - set(names):
        return "peer_catalog_missing_reviewed_tool"
    if set(names) - set(by_name) - set(optional_names):
        return "peer_catalog_extra_tool"
    if set(optional_names) - set(names):
        return "peer_catalog_optional_tool_missing"
    for tool in observed:
        expected = by_name.get(tool["name"])
        if expected is None:
            continue
        if set(tool) != set(expected):
            return "peer_catalog_descriptor_keys_mismatch"
        for field in DESCRIPTOR_FIELDS:
            if field in expected and canonical_fingerprint(tool[field]) != canonical_fingerprint(expected[field]):
                return f"peer_catalog_{field.strip('_')}_mismatch"
    return None


def evaluate_health_case(expect: str, *, configured_url: str, engineering_version: str,
                         container_image: str | None, health_before: dict[str, Any],
                         health_after: dict[str, Any], tool_names: list[str],
                         probe: dict[str, Any] | None, fixture_before: dict[str, int] | None,
                         fixture_after: dict[str, int] | None,
                         peer_requests: int | None, peer_control: int | None,
                         peer_tools: list[dict[str, Any]] | None = None,
                         reviewed_tools: list[dict[str, Any]] | None = None) -> tuple[str, str, dict[str, Any]]:
    """Return ``(status, reason, observed)`` for one Engineering health case.

    ``peer_requests`` counts the peer's log lines since Engineering started and
    ``peer_control`` lines of the same log that the harness itself caused.
    ``peer_tools`` is the peer's raw strict-full catalog and ``reviewed_tools``
    the reviewed capture; both are required for ``admitted_strict_91`` only.
    """

    observed: dict[str, Any] = {}
    try:
        require(expect in EXPECTATIONS, "expectation_unknown")
        problem = endpoint_problem(configured_url, case_form(*EXPECTATIONS[expect]))
        require(problem is None, problem or "")
        problem = engineering_image_problem(container_image)
        require(problem is None, problem or "")
        for observation in (health_before, health_after):
            problem = (health_problem(observation) or engineering_version_problem(observation, engineering_version)
                       or retired_health_problem(observation))
            require(problem is None, problem or "")
        require(isinstance(tool_names, list), "tool_names_unreadable")
        observed.update(
            configured_path=urlsplit(configured_url).path,
            retired_health_blocks=list(RETIRED_HEALTH_BLOCKS),
            listed_tool_count=len(tool_names),
            peer_requests=peer_requests,
            peer_control=peer_control,
            engineering_version=engineering_version,
            engineering_image=container_image,
        )
        problem = listed_names_problem(tool_names)
        require(problem is None, problem or "")
        require(isinstance(probe, dict), "probe_not_observed")
        observed["probe"] = dict(probe)
        require(probe == {"mcp_is_error": True, "refused_undispatched": True}, "delegated_read_not_refused")
        require(fixture_before is not None and fixture_after is not None, "fixture_not_observed")
        observed["fixture_delta"] = {key: fixture_after[key] - fixture_before[key] for key in fixture_after}
        require(all(fixture_after[key] == fixture_before[key] for key in FIXTURE_MUTATION_KEYS),
                "fixture_mutation_observed")
        problem = count_problem(peer_requests, control=peer_control)
        require(problem is None, problem or "")
        if expect == "admitted_strict_91":
            require(isinstance(reviewed_tools, list), "reviewed_capture_missing")
            require(peer_tools is not None, "peer_catalog_unobserved")
            problem = strict_catalog_problem(peer_tools, reviewed_tools, optional_names=OPTIONAL_NAMES)
            require(problem is None, problem or "")
            observed["peer_catalog"] = {
                "advertised": len(peer_tools), "reviewed_exact": len(reviewed_tools),
                "optional_on_wire": sorted(tool["name"] for tool in peer_tools if tool["name"] in OPTIONAL_NAMES),
                "duplicates": 0, "extras": 0, "missing": 0,
                # Diagnostic only: the advertised order decides this value.
                "wire_fingerprint": canonical_fingerprint({"tools": peer_tools}),
            }
    except LaneFailure as error:
        return "failed", str(error), observed
    return "passed", "", observed


def evaluate_gateway_case(configuration: str, name: str, *, source: dict[str, Any] | None,
                          configured_url: str, upstream_endpoint: str, engineering_version: str,
                          container_image: str | None,
                          health: dict[str, Any] | None) -> tuple[str, str, dict[str, Any]]:
    """Return ``(status, reason, observed)`` for one gateway-acceptance case."""

    observed: dict[str, Any] = {}
    try:
        require((configuration, name) in GATEWAY_CASES, "gateway_case_unlisted")
        version, optional = GATEWAY_CASES[(configuration, name)]
        form = case_form(configuration, name)
        for url in (configured_url, upstream_endpoint):
            problem = endpoint_problem(url, form)
            require(problem is None, problem or "")
        require(isinstance(source, dict), "acceptance_result_missing")
        require(source.get("result") == "PASS", "acceptance_result_not_pass")
        require(source.get("upstream_version") == version, "acceptance_version_mismatch")
        observed.update(configured_path=urlsplit(configured_url).path,
                        upstream_version=source.get("upstream_version"),
                        dynamic_tool_count=source.get("dynamic_tool_count"),
                        observed_catalog_fingerprint=source.get("observed_catalog_fingerprint"))
        problem = engineering_image_problem(container_image)
        require(problem is None, problem or "")
        problem = health_problem(health)
        require(problem is None, problem or "")
        problem = engineering_version_problem(health, engineering_version)
        require(problem is None, problem or "")
        observed["engineering_version"] = engineering_version
        observed["engineering_image"] = container_image
        problem = retired_health_problem(health)
        require(problem is None, problem or "")
        problem = count_problem(source.get("peer_requests_during_engineering"),
                                control=source.get("peer_request_control"))
        require(problem is None, problem or "")
        observed["peer_requests_during_engineering"] = 0
        on_wire = source.get("observed_optional_tools")
        exposed = source.get("optional_exposed_tools")
        require(isinstance(on_wire, list) and isinstance(exposed, list), "optional_accounting_missing")
        observed.update(observed_optional_tools=sorted(on_wire), optional_exposed_tools=sorted(exposed))
        require(source.get("dynamic_tool_count") == 0 and exposed == [], "delegated_read_exposed")
        if optional == "on_wire":
            require(sorted(on_wire) == sorted(OPTIONAL_NAMES), "filesystem_tools_not_on_wire")
        else:
            require(on_wire == [], "filesystem_disabled_tools_on_wire")
    except LaneFailure as error:
        return "failed", str(error), observed
    return "passed", "", observed


# --------------------------------------------------------------------------
# Observation (I/O)
# --------------------------------------------------------------------------

def http_json(url: str) -> dict[str, Any]:
    # An address, not a name the system would resolve (HAMCP-363).
    require(urlsplit(url).hostname == "127.0.0.1", "observation_not_loopback")
    with urllib.request.urlopen(harness_url(url), timeout=10) as response:  # noqa: S310 - loopback only
        value = json.loads(response.read(1_048_576).decode("utf-8"))
    require(isinstance(value, dict), "observation_not_object")
    return value


def container_image(container: str) -> str | None:
    require(ENGINEERING_CONTAINER.fullmatch(container) is not None, "engineering_container_name_invalid")
    completed = subprocess.run(["docker", "inspect", "--format", "{{.Config.Image}}", container],
                               capture_output=True, text=True, timeout=60, check=False)
    if completed.returncode != 0:
        return None
    return completed.stdout.strip() or None


def container_started_at(container: str) -> str:
    require(ENGINEERING_CONTAINER.fullmatch(container) is not None, "engineering_container_name_invalid")
    completed = subprocess.run(["docker", "inspect", "--format", "{{.State.StartedAt}}", container],
                               capture_output=True, text=True, timeout=60, check=True)
    started = completed.stdout.strip()
    require(STARTED_AT.fullmatch(started) is not None, "engineering_start_time_unreadable")
    return started


def peer_log(container: str, since: str | None = None) -> str:
    completed = subprocess.run(["docker", "logs", *(["--since", since] if since else []), container],
                               capture_output=True, text=True, timeout=60, check=True)
    return completed.stdout + completed.stderr


def peer_request_count(container: str, since: str | None = None) -> int:
    return len(parse_peer_requests(peer_log(container, since)))


def snapshot(fixture_stats_url: str | None, peer_container: str | None) -> dict[str, Any]:
    mark: dict[str, Any] = {}
    if fixture_stats_url:
        mark["fixture"] = fixture_totals(http_json(fixture_stats_url))
    if peer_container:
        mark["peer_requests"] = peer_request_count(peer_container)
    return mark


def decoded_content(result: Any) -> dict[str, Any] | None:
    text = "".join(getattr(item, "text", "") or "" for item in getattr(result, "content", []) or [])
    try:
        value = json.loads(text)
    except ValueError:
        return None
    return value if isinstance(value, dict) else None


def tool_text(result: Any) -> dict[str, Any] | None:
    """The JSON object a successful tool call returned; an MCP error result (``isError``) is never one."""

    if getattr(result, "isError", False) is not False:
        return None
    return decoded_content(result)


# How Engineering refuses a name that is not one of its tools: a former ha-mcp
# read, or a name it never had. "DelegatedToolNotAdmitted" is not here: it
# means that delegated reads are admitted.
REFUSALS = (("UpstreamNotAdmitted", "upstream_not_admitted"),
            ("CoreRequirementUnmapped", "core_requirement_unmapped"))
NOTHING_SENT = {"core_authority_acquired": False, "provider_dispatch_occurred": False,
                "upstream_attempted": False, "home_assistant_request_count": 0, "upstream_request_count": 0}


def refused_undispatched(result: Any, name: str) -> bool:
    """Engineering refused ``name`` as no tool of its own and says that it sent nothing anywhere."""

    value = decoded_content(result)
    if getattr(result, "isError", None) is not True or value is None:
        return False
    details = value.get("details")
    if value.get("success") is not False or value.get("operation") != name or not isinstance(details, dict):
        return False
    return ((value.get("error"), details.get("reason")) in REFUSALS
            and all(type(details.get(key)) is type(nothing) and details[key] == nothing
                    for key, nothing in NOTHING_SENT.items()))


def probe_evidence(result: Any) -> dict[str, Any]:
    """What the call of a delegated read that no longer exists returned."""

    return {"mcp_is_error": getattr(result, "isError", None) is True,
            "refused_undispatched": refused_undispatched(result, PROBE_TOOL)}


async def peer_catalog(endpoint: str) -> list[dict[str, Any]]:
    """Every descriptor the loopback peer advertises on ``endpoint``, all pages."""

    from mcp import ClientSession
    from mcp.client.streamable_http import streamablehttp_client

    require(urlsplit(endpoint).hostname == "127.0.0.1", "peer_not_loopback")
    tools: list[dict[str, Any]] = []
    async with streamablehttp_client(harness_url(endpoint)) as (read, write, _):
        async with ClientSession(read, write) as session:
            await session.initialize()
            cursor = None
            for _ in range(MAX_PEER_CATALOG_PAGES):
                result = await session.list_tools(cursor)
                tools.extend(tool.model_dump(mode="json", by_alias=True, exclude_none=True)
                             for tool in result.tools)
                cursor = result.nextCursor
                if not cursor:
                    return tools
    raise LaneFailure("peer_catalog_unbounded")


async def engineering_session(endpoint: str, *, probe: bool) -> tuple[dict[str, Any], list[str], dict[str, Any] | None]:
    from mcp import ClientSession
    from mcp.client.streamable_http import streamablehttp_client

    require(urlsplit(endpoint).hostname == "127.0.0.1", "engineering_not_loopback")
    async with streamablehttp_client(harness_url(endpoint)) as (read, write, _):
        async with ClientSession(read, write) as session:
            await session.initialize()
            names = sorted(tool.name for tool in (await session.list_tools()).tools)
            probe_result = None
            if probe:
                probe_result = probe_evidence(await session.call_tool(PROBE_TOOL, PROBE_ARGUMENTS))
            health = tool_text(await session.call_tool(HEALTH_TOOL, {"check_ha": False}))
            require(isinstance(health, dict), "health_unreadable")
            return health, names, probe_result


def command_health_case(args: argparse.Namespace,
                        session: Callable[..., Any] = engineering_session,
                        catalog: Callable[..., Any] = peer_catalog) -> int:
    configuration, name = EXPECTATIONS[args.expect]
    require(args.configuration == configuration and args.case == name, "health_case_mismatch")
    form = case_form(configuration, name)
    try:
        # The window opens at --mark, taken before Engineering started, or else at
        # the container's own start time, and stays open for a quiet period.
        mark = json.loads(Path(args.mark).read_text(encoding="utf-8")) if args.mark else None
        peer = args.peer_container or PEER_CONTAINER
        started = None if mark is not None else container_started_at(args.engineering_container)
        health_before, _, _ = asyncio.run(session(args.engineering_endpoint, probe=False))
        fixture_before = (mark if mark is not None else snapshot(args.fixture_stats_url, None)).get("fixture")
        time.sleep(min(args.wait_seconds, QUIET_SECONDS))
        health_after, names, probe = asyncio.run(session(args.engineering_endpoint, probe=True))
        fixture_after = fixture_totals(http_json(args.fixture_stats_url)) if args.fixture_stats_url else None
        if mark is not None:
            # The earlier harness requests are the control.
            control = mark.get("peer_requests")
            requests = peer_request_count(peer) - control if type(control) is int else None
        else:
            requests, control = peer_request_count(peer, started), None
        peer_tools = reviewed_tools = None
        upstream = getattr(args, "upstream_endpoint", None)
        if args.expect == "admitted_strict_91":
            # Listed after the window closed. The same reading of the log must then
            # show this session, or the zero above would prove nothing.
            require(upstream is not None, "peer_endpoint_missing")
            problem = endpoint_problem(upstream, form)
            require(problem is None, problem or "")
            reviewed_tools = load_reviewed_91_capture()
            peer_tools = asyncio.run(catalog(upstream))
            if mark is None:
                control = peer_request_count(peer, started) - requests
        else:
            require(upstream is None, "peer_catalog_outside_strict_admission")
        status, reason, observed = evaluate_health_case(
            args.expect, configured_url=args.configured_url,
            engineering_version=args.expected_engineering_version,
            container_image=container_image(args.engineering_container), health_before=health_before,
            health_after=health_after, tool_names=names, probe=probe,
            fixture_before=fixture_before, fixture_after=fixture_after, peer_requests=requests,
            peer_control=control, peer_tools=peer_tools, reviewed_tools=reviewed_tools)
    except LaneFailure as error:
        status, reason, observed = "failed", str(error), {}
    except Exception as error:  # noqa: BLE001 - any observation failure fails the case
        status, reason, observed = "failed", "observation_failed: " + bounded(type(error).__name__, 64), {}
    write_json(Path(args.output), case_result(name, status, form=form, reason=reason, observed=observed))
    print(f"{configuration} {name}: {status}{(' (' + reason + ')') if reason else ''}")
    return 0 if status == "passed" else 1


def command_gateway_case(args: argparse.Namespace,
                         session: Callable[..., Any] = engineering_session) -> int:
    require(args.case in case_names(args.configuration), "gateway_case_unlisted")
    form = case_form(args.configuration, args.case)
    try:
        path = Path(args.source)
        source = json.loads(path.read_text(encoding="utf-8")) if path.is_file() else None
        health = None
        if isinstance(source, dict) and source.get("result") == "PASS":
            health, _, _ = asyncio.run(session(args.engineering_endpoint, probe=False))
        status, reason, observed = evaluate_gateway_case(
            args.configuration, args.case, source=source, configured_url=args.configured_url,
            upstream_endpoint=args.upstream_endpoint,
            engineering_version=args.expected_engineering_version,
            container_image=container_image(args.engineering_container), health=health)
    except LaneFailure as error:
        status, reason, observed = "failed", str(error), {}
    except Exception as error:  # noqa: BLE001 - any observation failure fails the case
        status, reason, observed = "failed", "observation_failed: " + bounded(type(error).__name__, 64), {}
    write_json(Path(args.output), case_result(args.case, status, form=form, reason=reason, observed=observed))
    print(f"{args.configuration} {args.case}: {status}{(' (' + reason + ')') if reason else ''}")
    return 0 if status == "passed" else 1


def peer_command(row: dict[str, Any], role: str, *, filesystem: str) -> list[str]:
    """Return the docker command for one digest-pinned peer from the reviewed registry row."""

    image = row.get("upstream_image")
    index = row.get("image_index_digest")
    version = row.get("upstream_version")
    require(isinstance(image, str) and isinstance(index, str) and DIGEST.fullmatch(index) is not None
            and image.endswith("@" + index), "peer_row_not_digest_pinned")
    require(role == "candidate", "peer_role_unexpected")
    require(version == CANDIDATE_VERSION, "peer_row_version_unexpected")
    require(filesystem in ("enabled", "disabled"), "peer_filesystem_mode_invalid")
    command = ["docker", "run", "--detach", "--network", "host", "--name", PEER_CONTAINER,
               "--read-only", "--tmpfs", "/tmp", "--tmpfs", "/home/mcpuser/.ha-mcp",
               "-e", f"HOMEASSISTANT_URL={FIXTURE_HA_URL}", "-e", f"HOMEASSISTANT_TOKEN={SYNTHETIC_HA_TOKEN}",
               "-e", "MCP_HOST=127.0.0.1", "-e", f"MCP_PORT={PEER_PORT}",
               "-e", f"MCP_SECRET_PATH={PEER_SECRET_PATH}", "-e", "HA_MCP_DISABLE_SETTINGS_UI=true"]
    # 9.1 app options from the lane contract; only the filesystem toggle varies.
    command += ["-e", "ENABLE_TOOL_SEARCH=true", "-e", "ENABLE_BETA_FEATURES=true",
                "-e", "HAMCP_ENABLE_FILESYSTEM_TOOLS=" + ("true" if filesystem == "enabled" else "false"),
                "-e", "READ_ONLY_MODE=false"]
    return command + [image, "ha-mcp-web"]


def engineering_command(*, name: str, image: str, data_dir: str, mcp_port: int, approval_port: int,
                        upstream_url: str) -> list[str]:
    require(ENGINEERING_CONTAINER.fullmatch(name) is not None, "engineering_container_name_invalid")
    require(image in ENGINEERING_IMAGES, "engineering_image_not_allowed")
    form = classify_form(upstream_url)
    require(form in ("legacy", "strict_full") and endpoint_problem(upstream_url, form) is None,
            "engineering_upstream_url_not_lane_value")
    require(all(18000 <= port < 18400 for port in (mcp_port, approval_port)), "engineering_port_out_of_range")
    return ["docker", "run", "--detach", "--rm", "--network", "host",
            "--add-host", "abcdef12-ha-mcp:127.0.0.1", "--add-host", "supervisor:127.0.0.1",
            "--name", name, "-v", f"{data_dir}:/data",
            "-e", "HA_URL=http://supervisor:18123/core", "-e", f"HA_TOKEN={SYNTHETIC_HA_TOKEN}",
            "-e", f"SUPERVISOR_TOKEN={SYNTHETIC_HA_TOKEN}",
            "-e", f"MCP_PORT={mcp_port}", "-e", f"APPROVAL_INGRESS_PORT={approval_port}",
            "-e", f"UPSTREAM_DASHBOARD_MCP_URL={upstream_url}", image]


def http_status(url: str) -> int | None:
    try:
        with urllib.request.urlopen(harness_url(url), timeout=2) as response:  # noqa: S310 - loopback only
            return response.status
    except urllib.error.HTTPError as error:
        return error.code
    except (urllib.error.URLError, OSError):
        return None


def wait_for(url: str, accept: Callable[[int | None], bool], seconds: float) -> bool:
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if accept(http_status(url)):
            return True
        time.sleep(1)
    return False


def command_start_peer(args: argparse.Namespace) -> int:
    peers = json.loads(args.peers)
    require(isinstance(peers, dict) and isinstance(peers.get(args.role), dict), "peer_role_absent")
    row = peers[args.role]
    command = peer_command(row, args.role, filesystem=args.filesystem)
    subprocess.run(["docker", "rm", "-f", PEER_CONTAINER], capture_output=True, timeout=120, check=False)
    subprocess.run(command, capture_output=True, timeout=300, check=True)
    require(wait_for(PEER_READY_URL, lambda status: status is not None, 90), "peer_not_listening")
    installed = subprocess.run(["docker", "exec", PEER_CONTAINER, "python", "-c",
                                'from importlib.metadata import version; print(version("ha-mcp"))'],
                               capture_output=True, text=True, timeout=120, check=True).stdout.strip()
    require(installed == row["upstream_version"], "peer_installed_version_mismatch")
    print(f"peer {args.role} {installed} ({row['image_index_digest']}) filesystem {args.filesystem}")
    return 0


def command_start_engineering(args: argparse.Namespace) -> int:
    command = engineering_command(name=args.name, image=args.image, data_dir=args.data_dir,
                                  mcp_port=args.mcp_port, approval_port=args.approval_port,
                                  upstream_url=args.upstream_url)
    data = Path(args.data_dir)
    data.mkdir(parents=True, exist_ok=True)
    options = data / "options.json"
    if not options.exists():
        options.write_text(json.dumps(ENGINEERING_OPTIONS, indent=2) + "\n", encoding="utf-8")
    for container in args.stop:
        require(ENGINEERING_CONTAINER.fullmatch(container) is not None, "engineering_container_name_invalid")
        subprocess.run(["docker", "rm", "-f", container], capture_output=True, timeout=120, check=False)
    subprocess.run(command, capture_output=True, timeout=300, check=True)
    require(wait_for(f"http://127.0.0.1:{args.mcp_port}/ready", lambda status: status == 200, 120),
            "engineering_not_ready")
    print(f"engineering {args.name} ({args.image}) ready on {classify_form(args.upstream_url)}")
    return 0


def command_mark(args: argparse.Namespace) -> int:
    write_json(Path(args.output), snapshot(args.fixture_stats_url, args.peer_container))
    return 0


def parser() -> argparse.ArgumentParser:
    root = argparse.ArgumentParser(description=__doc__)
    commands = root.add_subparsers(dest="command", required=True)

    mark = commands.add_parser("mark", help="record fixture counters and the peer request-log position")
    mark.add_argument("--fixture-stats-url")
    mark.add_argument("--peer-container")
    mark.add_argument("--output", required=True)
    mark.set_defaults(handler=command_mark)

    health = commands.add_parser("health-case", help="observe that Engineering leaves the configured ha-mcp peer alone")
    health.add_argument("--configuration", required=True, choices=sorted(CASES))
    health.add_argument("--case", required=True)
    health.add_argument("--expect", required=True, choices=sorted(EXPECTATIONS))
    health.add_argument("--engineering-endpoint", required=True)
    health.add_argument("--configured-url", required=True)
    health.add_argument("--expected-engineering-version", required=True)
    health.add_argument("--engineering-container", required=True)
    health.add_argument("--fixture-stats-url")
    health.add_argument("--peer-container")
    health.add_argument("--upstream-endpoint",
                        help="loopback strict-full peer endpoint; admitted_strict_91 only")
    health.add_argument("--mark")
    health.add_argument("--wait-seconds", type=float, default=90.0)
    health.add_argument("--output", required=True)
    health.set_defaults(handler=command_health_case)

    gateway = commands.add_parser("gateway-case", help="record one acceptance case with retired ha-mcp health")
    gateway.add_argument("--configuration", required=True, choices=sorted(CASES))
    gateway.add_argument("--case", required=True)
    gateway.add_argument("--source", required=True)
    gateway.add_argument("--engineering-endpoint", required=True)
    gateway.add_argument("--configured-url", required=True)
    gateway.add_argument("--upstream-endpoint", required=True)
    gateway.add_argument("--expected-engineering-version", required=True)
    gateway.add_argument("--engineering-container", required=True)
    gateway.add_argument("--output", required=True)
    gateway.set_defaults(handler=command_gateway_case)

    peer = commands.add_parser("start-peer", help="start one digest-pinned ha-mcp peer from the lane row")
    peer.add_argument("--peers", required=True)
    peer.add_argument("--role", required=True, choices=("candidate",))
    peer.add_argument("--filesystem", default="enabled", choices=("enabled", "disabled"))
    peer.set_defaults(handler=command_start_peer)

    engineering = commands.add_parser("start-engineering", help="start one Engineering container and wait for /ready")
    engineering.add_argument("--name", required=True)
    engineering.add_argument("--image", required=True)
    engineering.add_argument("--data-dir", required=True)
    engineering.add_argument("--mcp-port", required=True, type=int)
    engineering.add_argument("--approval-port", required=True, type=int)
    engineering.add_argument("--upstream-url", required=True)
    engineering.add_argument("--stop", action="append", default=[])
    engineering.set_defaults(handler=command_start_engineering)
    return root


def main(argv: list[str] | None = None) -> int:
    args = parser().parse_args(argv)
    try:
        return args.handler(args)
    except LaneFailure as error:
        print(f"exact-image admission runner refused: {error}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
