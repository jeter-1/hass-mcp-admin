#!/usr/bin/env python3
"""HAMCP-319 section 5.1 case runners for the 91_only lane.

``gateway-case`` observes a real Engineering container beside the synthetic
Home Assistant fixture and writes exactly one bounded case result through the
lane module's ``case_result``. A result is ``passed`` only when every
assertion for that case was observed; any missing observation, transport
error or unexpected value writes ``failed`` and exits nonzero. No subcommand
ever writes ``skipped``.

HAMCP-652 (release 2.21.0): this server has no ha-mcp part and the lane starts
no ha-mcp container. The case names, and the name of the configuration, keep
the words the lane manifest already uses.

HAMCP-437 (release 2.9.0): the side_by_side lane is retired with the
beta.7 in-place rollback stage and the persisted-data transitions it carried
(HAMCP-405).

All traffic is loopback. The only secrets are the synthetic values the lane
workflow already uses.
"""

from __future__ import annotations

import argparse
import asyncio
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
    LaneFailure,
    bounded,
    case_result,
    require,
    write_json,
)

HEALTH_TOOL = "get_server_health"
HEALTH_ERROR_FIELDS = ("error", "error_code", "errors")
# HAMCP-897: every former ha-mcp block of ``get_server_health`` is exactly this.
RETIRED_HEALTH_BLOCKS = ("upstream_dashboard", "upstream_read_gateway", "delegated_tools")
RETIRED_HEALTH = {"status": "retired"}
LANE_ENGINEERING_IMAGE = "engineering-admission-lane:test"
ENGINEERING_IMAGES = frozenset({LANE_ENGINEERING_IMAGE})
SYNTHETIC_HA_TOKEN = "synthetic-read-gateway-token"
ENGINEERING_OPTIONS = {
    "access_secret": "synthetic-engineering-access-secret",
    "audit_enabled": True,
    "prewarm_enabled": False,
    "rate_limit_per_minute": 600,
    "rate_limit_burst": 100,
    "approval_notification_service": "notify.mobile_app_beta31_fixture",
}
ENGINEERING_CONTAINER = re.compile(r"engineering-admission-[a-z0-9-]{1,40}")
GATEWAY_CASES = frozenset({("91_only", "91_parity_read_gateway_acceptance")})


# --------------------------------------------------------------------------
# Pure checks
# --------------------------------------------------------------------------

def retired_health_problem(health: dict[str, Any]) -> str | None:
    """Every former ha-mcp block must be exactly ``retired``: no state, count or error beside it."""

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


def evaluate_gateway_case(configuration: str, name: str, *, source: dict[str, Any] | None,
                          engineering_version: str,
                          container_image: str | None,
                          health: dict[str, Any] | None) -> tuple[str, str, dict[str, Any]]:
    """Return ``(status, reason, observed)`` for one gateway-acceptance case."""

    observed: dict[str, Any] = {}
    try:
        require((configuration, name) in GATEWAY_CASES, "gateway_case_unlisted")
        require(isinstance(source, dict), "acceptance_result_missing")
        require(source.get("result") == "PASS", "acceptance_result_not_pass")
        observed.update(dynamic_tool_count=source.get("dynamic_tool_count"),
                        engineering_tool_count=source.get("engineering_tool_count"))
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
        require(type(source.get("dynamic_tool_count")) is int and source["dynamic_tool_count"] == 0,
                "dynamic_tool_listed")
    except LaneFailure as error:
        return "failed", str(error), observed
    return "passed", "", observed


# --------------------------------------------------------------------------
# Observation (I/O)
# --------------------------------------------------------------------------

def container_image(container: str) -> str | None:
    require(ENGINEERING_CONTAINER.fullmatch(container) is not None, "engineering_container_name_invalid")
    completed = subprocess.run(["docker", "inspect", "--format", "{{.Config.Image}}", container],
                               capture_output=True, text=True, timeout=60, check=False)
    if completed.returncode != 0:
        return None
    return completed.stdout.strip() or None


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


async def engineering_session(endpoint: str) -> dict[str, Any]:
    from mcp import ClientSession
    from mcp.client.streamable_http import streamablehttp_client

    require(urlsplit(endpoint).hostname == "127.0.0.1", "engineering_not_loopback")
    async with streamablehttp_client(harness_url(endpoint)) as (read, write, _):
        async with ClientSession(read, write) as session:
            await session.initialize()
            health = tool_text(await session.call_tool(HEALTH_TOOL, {"check_ha": False}))
            require(isinstance(health, dict), "health_unreadable")
            return health


def command_gateway_case(args: argparse.Namespace,
                         session: Callable[..., Any] = engineering_session) -> int:
    require(args.case in CASES[args.configuration], "gateway_case_unlisted")
    try:
        path = Path(args.source)
        source = json.loads(path.read_text(encoding="utf-8")) if path.is_file() else None
        health = None
        if isinstance(source, dict) and source.get("result") == "PASS":
            health = asyncio.run(session(args.engineering_endpoint))
        status, reason, observed = evaluate_gateway_case(
            args.configuration, args.case, source=source,
            engineering_version=args.expected_engineering_version,
            container_image=container_image(args.engineering_container), health=health)
    except LaneFailure as error:
        status, reason, observed = "failed", str(error), {}
    except Exception as error:  # noqa: BLE001 - any observation failure fails the case
        status, reason, observed = "failed", "observation_failed: " + bounded(type(error).__name__, 64), {}
    write_json(Path(args.output), case_result(args.case, status, reason=reason, observed=observed))
    print(f"{args.configuration} {args.case}: {status}{(' (' + reason + ')') if reason else ''}")
    return 0 if status == "passed" else 1


def engineering_command(*, name: str, image: str, data_dir: str, mcp_port: int, approval_port: int) -> list[str]:
    require(ENGINEERING_CONTAINER.fullmatch(name) is not None, "engineering_container_name_invalid")
    require(image in ENGINEERING_IMAGES, "engineering_image_not_allowed")
    require(all(18000 <= port < 18400 for port in (mcp_port, approval_port)), "engineering_port_out_of_range")
    return ["docker", "run", "--detach", "--rm", "--network", "host",
            "--add-host", "supervisor:127.0.0.1",
            "--name", name, "-v", f"{data_dir}:/data",
            "-e", "HA_URL=http://supervisor:18123/core", "-e", f"HA_TOKEN={SYNTHETIC_HA_TOKEN}",
            "-e", f"SUPERVISOR_TOKEN={SYNTHETIC_HA_TOKEN}",
            "-e", f"MCP_PORT={mcp_port}", "-e", f"APPROVAL_INGRESS_PORT={approval_port}", image]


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


def command_start_engineering(args: argparse.Namespace) -> int:
    command = engineering_command(name=args.name, image=args.image, data_dir=args.data_dir,
                                  mcp_port=args.mcp_port, approval_port=args.approval_port)
    data = Path(args.data_dir)
    data.mkdir(parents=True, exist_ok=True)
    options = data / "options.json"
    if not options.exists():
        options.write_text(json.dumps(ENGINEERING_OPTIONS, indent=2) + "\n", encoding="utf-8")
    subprocess.run(command, capture_output=True, timeout=300, check=True)
    require(wait_for(f"http://127.0.0.1:{args.mcp_port}/ready", lambda status: status == 200, 120),
            "engineering_not_ready")
    print(f"engineering {args.name} ({args.image}) ready")
    return 0


def parser() -> argparse.ArgumentParser:
    root = argparse.ArgumentParser(description=__doc__)
    commands = root.add_subparsers(dest="command", required=True)

    gateway = commands.add_parser("gateway-case", help="record one acceptance case with retired ha-mcp health")
    gateway.add_argument("--configuration", required=True, choices=sorted(CASES))
    gateway.add_argument("--case", required=True)
    gateway.add_argument("--source", required=True)
    gateway.add_argument("--engineering-endpoint", required=True)
    gateway.add_argument("--expected-engineering-version", required=True)
    gateway.add_argument("--engineering-container", required=True)
    gateway.add_argument("--output", required=True)
    gateway.set_defaults(handler=command_gateway_case)

    engineering = commands.add_parser("start-engineering", help="start one Engineering container and wait for /ready")
    engineering.add_argument("--name", required=True)
    engineering.add_argument("--image", required=True)
    engineering.add_argument("--data-dir", required=True)
    engineering.add_argument("--mcp-port", required=True, type=int)
    engineering.add_argument("--approval-port", required=True, type=int)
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
