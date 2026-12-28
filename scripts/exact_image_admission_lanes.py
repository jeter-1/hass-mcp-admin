"""HAMCP-319 exact-image admission lanes: manifest writer and gate.

Design section 5.1 (``docs/HAMCP_319_PHASE2_DESIGN.md``) accepted each ha-mcp
configuration separately. HAMCP-437 (release 2.9.0) kept one, ``91_only``.
HAMCP-652 (release 2.21.0) removed ha-mcp: the lane now runs the cases that
prove this server's own tools on the built image, and no peer is started. The
configuration, case and schema names stay as they were. The lane runs on amd64
and on arm64, and each run writes an acceptance manifest: Engineering commit,
the case list, executed count and every skip with its reason. A missing lane,
or a listed case that did not execute, leaves the configuration unaccepted and
is a completion blocker [R5]; it is never downgraded.

This module owns:

* ``CASES``: the fixed case list of every configuration. The manifest writer and
  the gate both use it, so a lane cannot shorten its own list.
* ``write-manifest``: one manifest per lane. A dormant lane writes
  ``NOT_EXECUTED`` with its reason and executes nothing. An active lane is
  ``PASS`` only when every listed case executed and passed; a case with no
  result is recorded as not executed and fails the lane;
* ``gate``: verifies both manifests together. A missing or duplicate lane, a
  listed-but-unexecuted or skipped case in an active lane, a dormant lane that
  reports a result, or a state that differs from the derived matrix fails.

Nothing here opens a network connection, and every recorded value is bounded
and secret-free.
"""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import re
import sys
from typing import Any

SCRIPTS = Path(__file__).resolve().parent
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

SCHEMA = "hamcp319-exact-image-acceptance-manifest/v1"
CONFIGURATIONS = ("91_only",)
ARCHITECTURES = ("amd64", "arm64")
REQUIRED_LANES = frozenset((c, a) for c in CONFIGURATIONS for a in ARCHITECTURES)
STATES = ("active", "dormant")
STATUSES = ("passed", "failed", "skipped", "not_executed")
RESULTS = ("PASS", "FAIL", "NOT_EXECUTED")
DIGEST = re.compile(r"sha256:[0-9a-f]{64}")
COMMIT = re.compile(r"[0-9a-f]{40}")
CASE_NAME = re.compile(r"[a-z0-9_]{1,80}")
MAX_REASON = 300

# The section 5.1 case list per configuration. Order is the manifest order.
CASES: dict[str, tuple[str, ...]] = {
    "91_only": (
        "91_parity_read_gateway_acceptance",
        "91_typed_controls_verified_readback",
        "91_governed_dashboard_verified_readback",
        "91_typed_public_verified_readback",
    ),
}
MANIFEST_KEYS = frozenset({
    "schema", "configuration", "architecture", "runner", "state", "result", "dormant_reason",
    "engineering_commit", "cases", "case_count", "executed_count", "skips",
})


class LaneFailure(RuntimeError):
    """One bounded lane assertion failed; the message is a fixed category."""


def require(condition: bool, category: str) -> None:
    if not condition:
        raise LaneFailure(category)


def bounded(text: Any, limit: int = MAX_REASON) -> str:
    value = " ".join(str(text).split())
    return value[:limit]


def write_json(path: Path, value: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, indent=2, sort_keys=True) + "\n", encoding="utf-8")


def case_result(name: str, status: str, *, reason: str = "",
                observed: dict[str, Any] | None = None) -> dict[str, Any]:
    require(CASE_NAME.fullmatch(name) is not None, "case_name_invalid")
    require(status in ("passed", "failed", "skipped"), "case_status_invalid")
    return {"case": name, "status": status, "reason": bounded(reason), "observed": observed or {}}


# --------------------------------------------------------------------------
# Manifest writer
# --------------------------------------------------------------------------

def load_case_results(cases_dir: Path) -> dict[str, dict[str, Any]]:
    results = {}
    if cases_dir.is_dir():
        for path in sorted(cases_dir.glob("*.json")):
            value = json.loads(path.read_text(encoding="utf-8"))
            require(isinstance(value, dict) and value.get("case") == path.stem, "case_result_malformed")
            results[path.stem] = value
    return results


def governed_module():
    """The governed-evidence validator (imported lazily: it imports this module)."""

    import exact_image_admission_91_governed as governed
    return governed


def governed_operations() -> dict[str, tuple[str, ...]]:
    return governed_module().REQUIRED_OPERATIONS


def build_manifest(row: dict[str, Any], engineering_commit: str,
                   results: dict[str, dict[str, Any]]) -> dict[str, Any]:
    configuration, architecture, state = row.get("configuration"), row.get("architecture"), row.get("state")
    require(configuration in CASES and architecture in ARCHITECTURES and state in STATES, "manifest_row_invalid")
    require(COMMIT.fullmatch(engineering_commit or "") is not None, "manifest_engineering_commit_invalid")
    listed = CASES[configuration]
    require(set(results) <= set(listed), "manifest_unlisted_case_result")
    manifest: dict[str, Any] = {
        "schema": SCHEMA, "configuration": configuration, "architecture": architecture,
        "runner": row.get("runner"), "state": state, "engineering_commit": engineering_commit,
    }
    if state == "dormant":
        reason = bounded(row.get("dormant_reason") or "")
        require(reason != "", "manifest_dormant_reason_missing")
        # A dormant lane never executes anything; a case result here means a
        # step ran that must not have, so the lane refuses instead of reporting.
        require(not results, "manifest_dormant_lane_has_case_results")
        manifest.update(result="NOT_EXECUTED", dormant_reason=reason, skips=[], case_count=len(listed), executed_count=0,
                        cases=[{"name": name, "status": "not_executed", "reason": reason} for name in listed])
        return manifest
    cases, skips = [], []
    for name in listed:
        value = results.get(name)
        if value is None:
            cases.append({"name": name, "status": "not_executed",
                          "reason": "no result: this listed case was not executed in this lane"})
            continue
        status = value.get("status")
        require(status in ("passed", "failed", "skipped"), "manifest_case_status_invalid")
        reason = bounded(value.get("reason") or "")
        governed_case = name in governed_operations()
        if governed_case and status == "passed":
            # A governed case passes only when its own operation evidence proves
            # every required operation; the runner's verdict is never trusted.
            problem = governed_module().case_evidence_problem(name, value)
            if problem is not None:
                status, reason = "failed", bounded("evidence: " + problem)
        if status == "skipped":
            require(reason != "", "manifest_skip_without_reason")
            skips.append({"case": name, "reason": reason})
        entry = {"name": name, "status": status, "reason": reason}
        if governed_case and status != "skipped":
            entry["operations"] = governed_module().compact_operations(name, value.get("observed"))
        cases.append(entry)
    executed = sum(case["status"] in ("passed", "failed") for case in cases)
    passed = all(case["status"] == "passed" for case in cases)
    manifest.update(
        result="PASS" if passed else "FAIL", dormant_reason=None,
        skips=skips, case_count=len(listed), executed_count=executed, cases=cases)
    return manifest


def command_write_manifest(args: argparse.Namespace) -> int:
    row = json.loads(args.row)
    manifest = build_manifest(row, args.engineering_commit, load_case_results(Path(args.cases_dir)))
    write_json(Path(args.output), manifest)
    print(f"exact-image admission {manifest['configuration']} {manifest['architecture']}: "
          f"{manifest['result']} ({manifest['executed_count']}/{manifest['case_count']} executed)")
    if manifest["state"] == "dormant":
        print(f"::notice::{manifest['configuration']} {manifest['architecture']} dormant, "
              f"{manifest['dormant_reason']}")
        return 0
    return 0 if manifest["result"] == "PASS" else 1


# --------------------------------------------------------------------------
# Gate over all lanes
# --------------------------------------------------------------------------

def verify_manifests(manifests: list[dict[str, Any]], matrix: dict[str, Any],
                     engineering_commit: str) -> tuple[dict[str, str], list[str]]:
    """Return (per-configuration acceptance, errors). Any error fails the gate."""

    errors: list[str] = []
    rows = matrix.get("include") if isinstance(matrix, dict) else None
    expected: dict[tuple[str, str], dict[str, Any]] = {}
    for row in rows if isinstance(rows, list) else []:
        key = (row.get("configuration"), row.get("architecture")) if isinstance(row, dict) else None
        if key in expected:
            errors.append(f"matrix lane {key} is duplicated")
        expected[key] = row
    for key in sorted(REQUIRED_LANES - set(expected)):
        errors.append(f"required lane {key[0]} {key[1]} is missing from the derived matrix")
    for key in sorted(set(expected) - REQUIRED_LANES, key=str):
        errors.append(f"matrix lane {key} is not a section 5.1 lane")
    seen: dict[tuple[str, str], dict[str, Any]] = {}
    for manifest in manifests:
        key = (manifest.get("configuration"), manifest.get("architecture")) if isinstance(manifest, dict) else None
        if key not in REQUIRED_LANES:
            errors.append(f"manifest {key} is not a section 5.1 lane")
            continue
        if key in seen:
            errors.append(f"lane {key[0]} {key[1]} wrote more than one manifest")
            continue
        seen[key] = manifest
    for key in sorted(REQUIRED_LANES - set(seen)):
        errors.append(f"lane {key[0]} {key[1]} wrote no manifest (missing lane)")
    lane_ok: dict[tuple[str, str], str] = {}
    for key, manifest in sorted(seen.items()):
        label = f"lane {key[0]} {key[1]}"
        problems = manifest_problems(manifest, expected.get(key), engineering_commit)
        errors.extend(f"{label}: {problem}" for problem in problems)
        lane_ok[key] = "error" if problems else manifest.get("result")
    acceptance = {}
    for configuration in CONFIGURATIONS:
        states = [lane_ok.get((configuration, arch)) for arch in ARCHITECTURES]
        if all(state == "PASS" for state in states):
            acceptance[configuration] = "ACCEPTED"
        elif all(state == "NOT_EXECUTED" for state in states):
            acceptance[configuration] = "NOT ACCEPTED (dormant: not executed)"
        else:
            acceptance[configuration] = "NOT ACCEPTED"
    return acceptance, errors


def manifest_problems(manifest: dict[str, Any], row: dict[str, Any] | None, engineering_commit: str) -> list[str]:
    problems: list[str] = []
    if set(manifest) != MANIFEST_KEYS or manifest.get("schema") != SCHEMA:
        return ["manifest schema is not " + SCHEMA]
    configuration = manifest["configuration"]
    if row is None:
        return ["no derived matrix row for this lane"]
    if manifest["state"] != row.get("state"):
        problems.append(f"state {manifest['state']!r} differs from the derived state {row.get('state')!r}")
    if manifest["engineering_commit"] != engineering_commit:
        problems.append("Engineering commit is not this run's commit")
    cases = manifest["cases"]
    names = tuple(case.get("name") for case in cases) if isinstance(cases, list) else ()
    if names != CASES[configuration]:
        problems.append("case list differs from the section 5.1 list")
        return problems
    statuses = [case.get("status") for case in cases]
    executed = sum(status in ("passed", "failed") for status in statuses)
    if manifest["case_count"] != len(names) or manifest["executed_count"] != executed:
        problems.append("case or executed count does not match the case list")
    if manifest["skips"] != [{"case": c["name"], "reason": c.get("reason")} for c in cases if c["status"] == "skipped"]:
        problems.append("skip list does not match the skipped cases")
    if manifest["state"] == "dormant":
        if manifest["result"] != "NOT_EXECUTED":
            problems.append(f"dormant lane reported {manifest['result']!r}; a dormant lane is NOT_EXECUTED")
        if executed or any(status != "not_executed" for status in statuses):
            problems.append("dormant lane reports executed cases")
        if not manifest["dormant_reason"]:
            problems.append("dormant lane carries no reason")
        return problems
    if manifest["result"] != "PASS":
        problems.append(f"result is {manifest['result']!r}")
    unexecuted = [c["name"] for c in cases if c["status"] == "not_executed"]
    if unexecuted:
        problems.append("listed but not executed: " + ", ".join(unexecuted))
    skipped = [c["name"] for c in cases if c["status"] == "skipped"]
    if skipped:
        problems.append("skipped (completion blocker, never downgraded): " + ", ".join(skipped))
    failed = [c["name"] for c in cases if c["status"] == "failed"]
    if failed:
        problems.append("failed: " + ", ".join(failed))
    for case in cases:
        if case.get("name") in governed_operations() and case.get("status") == "passed":
            problem = governed_module().manifest_operations_problem(case["name"], case.get("operations"))
            if problem is not None:
                problems.append("governed evidence: " + problem)
    if executed != len(names):
        problems.append(f"executed {executed} of {len(names)} listed cases")
    return problems


def command_gate(args: argparse.Namespace) -> int:
    manifests = []
    for path in sorted(Path(args.manifests_dir).rglob("*.json")):
        try:
            manifests.append(json.loads(path.read_text(encoding="utf-8")))
        except ValueError:
            manifests.append({"configuration": None, "architecture": path.name})
    acceptance, errors = verify_manifests(manifests, json.loads(args.admission_matrix), args.engineering_commit)
    summary = {"schema": SCHEMA + "#gate", "acceptance": acceptance, "errors": errors,
               "result": "FAIL" if errors else "PASS",
               "lanes": [{"configuration": m.get("configuration"), "architecture": m.get("architecture"),
                          "state": m.get("state"), "result": m.get("result"),
                          "executed_count": m.get("executed_count"), "case_count": m.get("case_count")}
                         for m in manifests if isinstance(m, dict)]}
    write_json(Path(args.output), summary)
    lines = ["## HAMCP-319 exact-image admission lanes (design section 5.1)", "",
             "| Configuration | Acceptance |", "|---|---|"]
    lines += [f"| {name} | {value} |" for name, value in acceptance.items()]
    lines += ["", "| Lane | State | Result | Executed |", "|---|---|---|---|"]
    lines += [f"| {lane['configuration']} {lane['architecture']} | {lane['state']} | {lane['result']} | "
              f"{lane['executed_count']}/{lane['case_count']} |" for lane in summary["lanes"]]
    if errors:
        lines += ["", "**Gate errors:**", *[f"- {error}" for error in errors]]
    text = "\n".join(lines) + "\n"
    print(text)
    step_summary = os.environ.get("GITHUB_STEP_SUMMARY")
    if step_summary:
        with open(step_summary, "a", encoding="utf-8") as stream:
            stream.write(text)
    return 1 if errors else 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest="command", required=True)
    p = sub.add_parser("write-manifest")
    p.add_argument("--row", required=True)
    p.add_argument("--engineering-commit", required=True)
    p.add_argument("--cases-dir", required=True)
    p.add_argument("--output", required=True)
    p = sub.add_parser("gate")
    p.add_argument("--manifests-dir", required=True)
    p.add_argument("--admission-matrix", required=True)
    p.add_argument("--engineering-commit", required=True)
    p.add_argument("--output", required=True)
    args = parser.parse_args(argv)
    try:
        return {"write-manifest": command_write_manifest, "gate": command_gate}[args.command](args)
    except LaneFailure as exc:
        print(f"exact-image admission lane refused: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
