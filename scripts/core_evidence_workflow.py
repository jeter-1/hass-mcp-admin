"""CI-only detector, preparation and unsigned candidate assembly (HAMCP-279)."""
import argparse
import base64
import copy
from collections import namedtuple
from dataclasses import asdict
from datetime import datetime
import json
import os
from pathlib import Path
import subprocess
import sys

from core_release_evidence import (BINDINGS_FILE, EXTERNAL_DEPENDENCY, LANE_GROUPS, ROOT, SHA, WITHHOLDABLE,
    bound_releases, canonical, compare_sources, context, derive_binding, digest, groups, manifest,
    passing_subset, read_json, run_identity, select_release, slot, stable_version, validate_provenance,
    verify_context, version_key)
from core_evidence_sources import CORE, REPOSITORY, github, image_provenance, source


def write(path, value):
    Path(path).write_bytes(canonical(value))


def output(**values):
    with open(os.environ["GITHUB_OUTPUT"], "a") as file:
        for key, value in values.items():
            file.write(key + "=" + (str(value).lower() if isinstance(value, bool) else str(value)) + "\n")


def summary(message):
    print(message, flush=True)
    if os.environ.get("GITHUB_STEP_SUMMARY"):
        with open(os.environ["GITHUB_STEP_SUMMARY"], "a") as file:
            file.write(message + "\n")


def journal(raw):
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
    from prepare_core_release_registry import parse_journal
    key = Ed25519PublicKey.from_public_bytes(base64.b64decode(
        (ROOT / "docs/evidence/hamcp222/core-public-key.txt").read_bytes().strip(), validate=True))
    value = parse_journal(raw, key)
    return value, key


def branch_file(ref, path):
    # Fixed repository and exact bounded branch names, never caller URLs.
    if ref not in ("registry", "main") and not (
            ref.startswith("registry-candidates/") and stable_version(ref.removeprefix("registry-candidates/"))):
        raise ValueError("unexpected source branch")
    value = github(f"repos/{REPOSITORY}/contents/{path}?ref={ref}", optional=True)
    if value is None:
        return None
    if value.get("type") != "file" or value.get("encoding") != "base64" or value["size"] > 2 * 1024 * 1024:
        raise ValueError("invalid branch artifact")
    raw = base64.b64decode(value["content"], validate=False)
    if len(raw) != value["size"]:
        raise ValueError("branch artifact size mismatch")
    return raw


def registry_input():
    ref = github(f"repos/{REPOSITORY}/git/ref/heads/registry", optional=True)
    if ref is None:
        return (ROOT / "upstream-trust/ha-core-release-registry.json").read_bytes(), False
    raw = branch_file("registry", "upstream-trust/ha-core-release-registry.json")
    if raw is None:
        raise ValueError("registry branch has no journal")
    return raw, True


def bound_entry(entry):
    from core_lane_bindings import REVIEWED_CORE_BINDINGS, provenance_name
    version = entry["version"]
    binding = REVIEWED_CORE_BINDINGS.get(version)
    if binding is not None:
        provenance = read_json(ROOT / "tests/fixtures" / provenance_name(version))
        if any(entry[k] != provenance[k] for k in provenance if k != "entry_id"):
            raise ValueError("signed predecessor disagrees with main binding provenance")
        return version, {"binding": asdict(binding), "provenance": provenance}
    # Previously inherited bindings are recovered ONLY from the evidence whose
    # exact bytes Josh signed into this predecessor's entry, never from live schema.
    raw = branch_file("registry-candidates/" + version, "core-review-evidence.json")
    if raw is None or digest(raw) != entry["evidence_sha256"]:
        raise ValueError("binding PR required: predecessor has no authenticated binding evidence")
    evidence = json.loads(raw)
    ctx = evidence["context"]
    verify_context(ctx, expected=ctx["run"])
    if (ctx.get("fixture") or ctx["provenance"]["version"] != version
            or any(entry[k] != ctx["provenance"][k] for k in ctx["provenance"] if k != "entry_id")):
        raise ValueError("predecessor binding evidence mismatch")
    return ctx["anchor"], {"binding": ctx["binding"], "provenance": ctx["provenance"]}


def new_context(anchor, binding, predecessor, mode, proof=None, fixture=False):
    value = {"model": "core-evidence-context-v1", "run": run_identity(),
             "manifest_sha256": digest(canonical(manifest())), "anchor": anchor,
             "binding": binding["binding"], "provenance": binding["provenance"],
             "predecessor": predecessor, "mode": mode, "proof": proof, "fixture": fixture}
    return verify_context(value)


def matrix_row(ctx, name):
    from support_window import load
    current = load()["ha_mcp"]["current"]
    if current["version"] != ctx["binding"]["child_consumer"]:
        raise ValueError("paired ha-mcp binding requires a binding PR")
    b = slot(ctx)
    return {"case": name, "lane": b["lane"], "support_slot": "release", "ha_version": b["version"],
            "ha_image": b["image"], "ha_mcp_version": current["version"],
            "ha_mcp_image": f"ghcr.io/homeassistant-ai/ha-mcp:{current['version']}@{current['image_index_digest']}",
            "ha_mcp_source_commit": current["source_commit"], "ha_mcp_source_sha256": current["source_archive_sha256"],
            "core_source_commit": b["source_commit"], "core_source_sha256": b["source_archive_sha256"],
            "alarmo": True, "context_sha256": digest(canonical(ctx))}


def group_matrix(rows, withhold):
    """D1: one lane-groups row per case and lane group, in groups.json order, carrying its lanes row's
    exact context binding. An owner-withheld group gets no row, so it has no producer."""
    names = [name for name in groups() if name in LANE_GROUPS and name not in withhold]
    return json.dumps({"include": [{"case": row["case"], "group": name, "context_sha256": row["context_sha256"],
                                    "core_source_commit": row["core_source_commit"],
                                    "core_source_sha256": row["core_source_sha256"]}
                                   for row in rows for name in names]})


def attempt_releases(artifacts, jobs):
    prefix = "core-release-attempt-"
    return {item["name"][len(prefix):] for item in [*artifacts, *jobs]
            if item["name"].startswith(prefix) and stable_version(item["name"][len(prefix):])}


def observed_attempts(run, artifacts, jobs):
    # Only the deliberately failing refusal job is terminal. An ordinary failed
    # attempt (API, identity, provenance, setup, lanes) remains retryable.
    prefix = "core-release-refused-"
    refused = {job["name"][len(prefix):] for job in jobs
               if job["name"].startswith(prefix) and job.get("conclusion") == "failure"
               and stable_version(job["name"][len(prefix):])}
    # A refusal keeps its run's head commit: HAMCP-755 checks the binding that head held.
    return [{"release": release, "status": run["status"], "conclusion": run["conclusion"], "outcome": "refused",
             "head_sha": run.get("head_sha")} if release in refused else
            {"release": release, "status": run["status"], "conclusion": run["conclusion"], "outcome": "attempt"}
            for release in sorted(attempt_releases(artifacts, jobs) | refused)]


# HAMCP-755 (A): a release refused only before its reviewed binding merged is retried once on schedule.
# Refusals are few (a schedule skips a refused release), so the distinct heads read are bounded.
REBOUND_HEAD_BOUND = 10
BINDINGS_FILE_BOUND = 1024 * 1024


def bindings_at(head):
    """The releases REVIEWED_CORE_BINDINGS held at one exact commit of this repository (contents API)."""
    if not isinstance(head, str) or not SHA.fullmatch(head):
        raise ValueError("refusal head is not an exact commit")
    value = github(f"repos/{REPOSITORY}/contents/{BINDINGS_FILE}?ref={head}")
    if (not isinstance(value, dict) or value.get("type") != "file" or value.get("encoding") != "base64"
            or value.get("path") != BINDINGS_FILE or type(value.get("size")) is not int
            or value["size"] > BINDINGS_FILE_BOUND or not isinstance(value.get("content"), str)):
        raise ValueError("invalid bindings file")
    raw = base64.b64decode(value["content"], validate=False)
    if len(raw) != value["size"]:
        raise ValueError("bindings file size mismatch")
    return bound_releases(raw)


def rebound(version, runs):
    """``{version}`` when it is bound now and every refusal of it ran on a head without that binding.

    One contents read per distinct refusal head. Any doubt (no exact head, too many heads, a read or
    parse failure) keeps the refusal terminal, as before, and says so in the summary. bindings_at
    refuses a head that is not an exact commit before any read.
    """
    from core_lane_bindings import REVIEWED_CORE_BINDINGS
    heads = [r.get("head_sha") for r in runs if r.get("release") == version and r.get("outcome") == "refused"]
    if version not in REVIEWED_CORE_BINDINGS or not heads:
        return frozenset()
    try:
        distinct = sorted(set(heads), key=str)
        if len(distinct) > REBOUND_HEAD_BOUND:
            raise ValueError("more refusal heads than the read bound")
        if any(version in bindings_at(head) for head in distinct):
            return frozenset()
    except Exception as error:
        summary("Binding retry for " + version + " not established (" + type(error).__name__
                + "); its refusal stays terminal.")
        return frozenset()
    return frozenset({version})


def unbound_refusal(version, runs, denied):
    """The warning for a release skipped only for want of a reviewed binding, or None.

    A revoked release, or one with a run pending or succeeded, is skipped for another reason.
    """
    from core_lane_bindings import REVIEWED_CORE_BINDINGS
    own = [r for r in runs if r.get("release") == version]
    if (version in REVIEWED_CORE_BINDINGS or version in denied
            or any(r.get("status") != "completed" or r.get("conclusion") == "success" for r in own)
            or not any(r.get("outcome") == "refused" for r in own)):
        return None
    return ("Core " + version + " was refused and has no reviewed binding: no evidence runs for it until "
            "a binding PR reaches main.")


# The six lane harnesses whose CI gate (core_lane_host.ci_context) admits only their REVIEWED_ANCHORS.
# Thread/Matter A2 has no list of its own: its CI context is A1's.
LANE_ANCHOR_MODULES = ("core_helper_value_local", "core_marketplace_read_local", "core_security_metadata_local",
                       "core_thread_matter_topology_local", "core_device_configuration_local",
                       "core_created_object_local")
LANE_ANCHOR_REFUSAL = "reviewed_binding_lane_anchor_missing"


def lanes_missing_anchor(version):
    """The lane harnesses that do not list ``version`` among their reviewed anchors."""
    import importlib
    return sorted(name for name in LANE_ANCHOR_MODULES if version not in importlib.import_module(name).REVIEWED_ANCHORS)


# HAMCP-656 (Q-H, D17): CI follows the support window's current Core, signed or not, so a signature is no
# longer what keeps a revoked Core out. The signed journal's revocations are, in acceptance and in main mode.
REVOKED_REFUSAL = "core_release_revoked"


def denied_core_versions(signed):
    """Core versions the signed journal revokes or denies, keyed by release identity (server, version).

    The runtime's registry-wide surface_denied (cache or witness write failure) is process state with no
    journal field, so a revocation is the only denial CI can observe.
    """
    from prepare_core_release_registry import CORE_IDENTITY, retained_denials
    return {version for identity, version in retained_denials(signed) if identity == CORE_IDENTITY}


def refusal_message(proof):
    if proof["inherited"] is not False or not proof["differing_files"]:
        raise ValueError("not an O3 refusal")
    return ("binding PR required: " + ", ".join(proof["differing_files"]) +
            "\nPredecessor commit: " + proof["predecessor_commit"] +
            "\nRelease commit: " + proof["release_commit"])


def fail_refusal(directory):
    if (directory / "refusal.json").exists():
        reason = read_json(directory / "refusal.json")
        message = reason["reason"] + ": " + ", ".join(reason.get("lanes") or reason.get("versions", []))
    else:
        message = refusal_message(read_json(directory / "comparison.json"))
    summary(message)
    raise SystemExit(message)


# Scheduled discovery reads newest-first and stops only after the page holding the
# newest signed version's own release record. Version comparison never ends the scan:
# a lower backport can be listed before a higher release. The bound therefore limits
# releases created after that predecessor (100 per page), not Core's history.
# Created-at order is enforced only across official stable records: GitHub's listing
# does not keep prereleases in created_at order (2026.4.0b10 follows 2026.4.0b9).
RELEASE_PAGE_BOUND = 10


def official(release):
    return (not release.get("draft") and not release.get("prerelease")
            and stable_version(release.get("tag_name")))


def listing_timestamp(value):
    # The one parser for both fields: an ISO 8601 string carrying a UTC offset.
    try:
        stamp = datetime.fromisoformat(value) if isinstance(value, str) else None
    except ValueError:
        stamp = None
    if stamp is None or stamp.utcoffset() is None:
        raise ValueError("release listing order cannot be established")
    return stamp


def listed_at(release):
    # created_at is the order checked. published_at is used only when created_at is
    # absent (missing or null); a present but invalid created_at refuses, never falls back.
    field = "published_at" if release.get("created_at") is None else "created_at"
    return listing_timestamp(release.get(field))


def discover_releases(entries, requested):
    if requested is not None:
        # Exact tag only, no listing; the version is checked before it shapes the path.
        if not stable_version(requested):
            raise ValueError("requested release is not an official stable release")
        release = github(f"{CORE}/releases/tags/{requested}", optional=True)
        if not isinstance(release, dict) or release.get("tag_name") != requested:
            raise ValueError("requested release is not an official stable release")
        return [release]
    if not entries:
        raise ValueError("binding PR required: no signed predecessor")
    predecessor = max((e["version"] for e in entries), key=version_key)
    releases = []; previous = None
    for page in range(1, RELEASE_PAGE_BOUND + 1):
        batch = github(f"{CORE}/releases?per_page=100&page={page}"); releases.extend(batch)
        for release in batch:
            stamp = listed_at(release)  # Every record read must carry a valid timestamp.
            if not official(release):
                # Never selectable and never the stop record: its position changes neither
                # the pages read nor the version selected, so it is not order-compared.
                continue
            if previous is not None and stamp > previous:
                raise ValueError("release listing is not newest-first")
            previous = stamp
        if any(official(r) and r["tag_name"] == predecessor for r in batch):
            return releases
        if len(batch) < 100:
            # Exhausted: the listing is the complete candidate set.
            return releases
    raise ValueError("release discovery did not reach the signed predecessor within the page bound")


# The workflow_dispatch withhold_groups input (HAMCP-443 part C): exactly these values, nothing parsed.
WITHHOLD_INPUTS = {"": [], "marketplace_read": ["marketplace_read"]}


def withhold_input(value):
    """The dispatch input as prepare's withhold list; any other value refuses."""
    if value not in WITHHOLD_INPUTS:
        raise ValueError("withhold_groups must be '' or 'marketplace_read'")
    return list(WITHHOLD_INPUTS[value])


def admit_withhold(withhold, acceptance, requested):
    """D6: an owner withhold is a manual dispatch for one named production release only."""
    withhold = list(withhold)
    if not withhold:
        return []
    if acceptance or os.environ.get("GITHUB_EVENT_NAME") != "workflow_dispatch" or not requested:
        raise ValueError("withhold requires a manual dispatch for one named production release")
    if len(set(withhold)) != len(withhold) or not set(withhold) <= WITHHOLDABLE:
        raise ValueError("withhold names a group that may not be withheld")
    return sorted(withhold)


# current: the support window's Core. signed_current: it is itself a signed entry. anchor_predecessor: the
# signed entry the real negative compares against (the newest signed entry below the current Core).
# fixture_target / fixture_predecessor: the signed pair the derived-path fixture row runs over;
# synthetic: a version strictly between them that no signed entry uses.
Acceptance = namedtuple("Acceptance", "current signed_current anchor_predecessor fixture_target "
                                      "fixture_predecessor synthetic")


def acceptance_target(entries, window=None, denied=frozenset()):
    """HAMCP-505, HAMCP-656: pull_request acceptance follows the support window's current Core.

    A signed current runs as a renewal (HAMCP-505). An unsigned current needs a reviewed binding and its
    committed fixture (never a signature) and runs the HAMCP-489 new-reviewed-anchor path over the newest
    signed entry below it; the derived-path fixture row then runs over that signed entry and its signed
    predecessor. Either way a signed predecessor must exist, and a Core the signed journal revokes or
    denies is refused. The synthetic fixture predecessor is a version strictly between the pair, so no
    signed entry uses it: the target's previous patch, else the predecessor's next.
    """
    if window is None:
        from support_window import load
        window = load()
    core = window.get("core") if isinstance(window, dict) else None
    current = core.get("current") if isinstance(core, dict) else None
    version = current.get("version") if isinstance(current, dict) else None
    if not stable_version(version):
        raise ValueError("acceptance requires the support window's current Core")
    if version in denied:
        raise ValueError(REVOKED_REFUSAL + ": " + version)
    signed = {e["version"]: e for e in entries}

    def below(top):
        older = [v for v in signed if version_key(v) < version_key(top)]
        if not older:
            raise ValueError("acceptance requires a signed predecessor below " + top)
        return signed[max(older, key=version_key)]
    if version in signed:
        target = signed[version]; anchor = predecessor = below(version)
    else:
        from core_lane_bindings import REVIEWED_CORE_BINDINGS
        if version not in REVIEWED_CORE_BINDINGS:
            raise ValueError("acceptance requires a signed current Core or a reviewed binding: " + version)
        anchor = below(version); target = anchor; predecessor = below(anchor["version"])
    low, high = version_key(predecessor["version"]), version_key(target["version"])
    candidates = ([".".join(map(str, (*high[:2], high[2] - 1)))] if high[2] else []) \
        + [".".join(map(str, (*low[:2], low[2] + 1)))]
    synthetic = next((v for v in candidates if low < version_key(v) < high), None)
    if synthetic is None:
        raise ValueError("acceptance has no free synthetic version between "
                         + predecessor["version"] + " and " + target["version"])
    return Acceptance(version, version in signed, anchor, target, predecessor, synthetic)


def prepare(directory, acceptance, requested, withhold=()):
    withhold = admit_withhold(withhold, acceptance, requested)
    directory.mkdir(parents=True, exist_ok=True)
    if acceptance:
        raw = (ROOT / "upstream-trust/ha-core-release-registry.json").read_bytes(); exists = False
    else:
        if os.environ.get("GITHUB_REF") != "refs/heads/main" or os.environ.get("GITHUB_REPOSITORY") != REPOSITORY:
            raise ValueError("automated detection requires protected main")
        raw, exists = registry_input()
    signed, _ = journal(raw)
    entries = [e.to_mapping() for e in signed.accepted.entries]
    (directory / "predecessor.json").write_bytes(raw)
    denied = denied_core_versions(signed)
    if acceptance:
        plan = acceptance_target(entries, denied=denied)
        older_entry = plan.anchor_predecessor
        older = source(older_entry["version"], directory)
        if older["commit"] != older_entry["source_commit"]:
            raise ValueError("signed predecessor tag SHA mismatch")
        newer = source(plan.current, directory)
        if plan.signed_current:
            anchor, binding = bound_entry(plan.fixture_target)
            coverage_predecessor = plan.current
            fixture_source = newer
        else:
            # HAMCP-656: no signature. The reviewed binding's committed fixture must equal the live source.
            from core_lane_bindings import REVIEWED_CORE_BINDINGS, provenance_name
            fixture = read_json(ROOT / "tests/fixtures" / provenance_name(plan.current))
            if (fixture["version"], fixture["source_commit"], fixture["source_tree"],
                    fixture["source_archive_sha256"]) != (plan.current, newer["commit"], newer["tree"],
                                                          newer["archive_sha256"]):
                raise ValueError("reviewed_binding_mismatch")
            anchor = plan.current
            binding = {"binding": asdict(REVIEWED_CORE_BINDINGS[plan.current]), "provenance": fixture}
            coverage_predecessor = older_entry["version"]
            fixture_source = older
        proof = compare_sources(older, newer)
        if proof["inherited"]:
            raise ValueError("real negative unexpectedly inherited")
        write(directory / "negative.json", proof)
        summary("Real negative: binding PR required — " + ", ".join(proof["differing_files"]))
        if not plan.signed_current and (missing := lanes_missing_anchor(plan.current)):
            raise ValueError(LANE_ANCHOR_REFUSAL + ": " + ", ".join(missing))
        ctx = new_context(anchor, binding, coverage_predecessor, "main")
        write(directory / "coverage.json", ctx)
        # Synthetic predecessor source ONLY. The actual target, digest and version
        # remain the signed target's; no fictitious image or fabricated real-tag identity is claimed.
        fixture_anchor, fixture_binding = (anchor, binding) if plan.signed_current else bound_entry(plan.fixture_target)
        identical = {**fixture_source, "version": plan.synthetic}
        fixture_proof = compare_sources(identical, fixture_source)
        synthetic = copy.deepcopy(fixture_binding); synthetic["provenance"]["version"] = plan.synthetic
        derived = derive_binding(synthetic, fixture_binding["provenance"], fixture_proof)
        fixture_ctx = new_context(fixture_anchor, derived, plan.synthetic, "derived", fixture_proof, fixture=True)
        write(directory / "fixture.json", fixture_ctx)
        write(directory / "baseline.json", plan.fixture_target)
        write(directory / "state.json", {"registry_exists": False, "acceptance": True, "withhold": []})
        rows = [matrix_row(ctx, "coverage"), matrix_row(fixture_ctx, "fixture")]
        output(refused=False, run=True, release=plan.current, matrix=json.dumps({"include": rows}),
               groups=group_matrix(rows, []), registry_exists=False)
        return
    releases = discover_releases(entries, requested)
    newest = select_release(releases, {e["version"] for e in entries}, [], requested)
    if newest is None:
        summary("No newer eligible stable Core release.")
        output(refused=False, run=False, release="none", matrix='{"include":[]}', groups='{"include":[]}', registry_exists=exists)
        return
    release_metadata = next(r for r in releases if r["tag_name"] == newest)
    # Candidate branches are a durable successful-assembly marker after artifact expiry.
    if github(f"repos/{REPOSITORY}/git/ref/heads/registry-candidates/{newest}", optional=True) is not None:
        summary("Candidate branch already exists; no repeated dispatch. Inspect its original run for recovery.")
        output(refused=False, run=False, release="none", matrix='{"include":[]}', groups='{"include":[]}', registry_exists=exists)
        return
    runs = []
    for page in range(1, 11):
        batch = github(f"repos/{REPOSITORY}/actions/workflows/core-release-evidence.yml/runs?per_page=100&page={page}")["workflow_runs"]
        for r in batch:
            if str(r["id"]) == os.environ["GITHUB_RUN_ID"] or r["created_at"] < release_metadata["published_at"]:
                continue
            # Production jobs upload their selected release marker under this exact
            # title even for scheduled detection; inspect retained run artifacts below.
            artifacts = github(f"repos/{REPOSITORY}/actions/runs/{r['id']}/artifacts?per_page=100")["artifacts"]
            # Job names survive artifact expiration. Keep a durable selected-release
            # receipt in GitHub's retained run record, including O3 refusals.
            jobs = []
            for job_page in range(1, 11):
                page_jobs = github(f"repos/{REPOSITORY}/actions/runs/{r['id']}/jobs?filter=all&per_page=100&page={job_page}")["jobs"]
                jobs.extend(page_jobs)
                if len(page_jobs) < 100:
                    break
            else:
                raise ValueError("job history exceeds pagination bound")
            runs.extend(observed_attempts(r, artifacts, jobs))
        if len(batch) < 100:
            break
    else:
        raise ValueError("run discovery exceeds pagination bound")
    retry_refused = os.environ.get("GITHUB_EVENT_NAME") == "workflow_dispatch" and requested == newest
    retry_bound = frozenset() if retry_refused else rebound(newest, runs)
    version = select_release(releases, {e["version"] for e in entries}, runs, newest,
                             retry_refused=retry_refused, withhold=withhold, rebound=retry_bound)
    if version is None:
        summary("No eligible stable release (already published, pending, succeeded or terminally refused).")
        if (message := unbound_refusal(newest, runs, denied)) is not None:
            # HAMCP-867: a terminal refusal skips every later schedule's jobs, so the run stays green.
            print("::warning::" + message, flush=True)
            summary(message)
        output(refused=False, run=False, release="none", matrix='{"include":[]} ', groups='{"include":[]}', registry_exists=exists)
        return
    if version in retry_bound:
        summary("Retrying " + version + ": every refusal ran on a head without its reviewed binding (HAMCP-755).")
    if version in denied:
        # HAMCP-656 C1: a release the signed journal revokes or denies is never assembled. Terminal, like O3.
        write(directory / "refusal.json", {"reason": REVOKED_REFUSAL, "versions": [version]})
        summary("Refused " + version + ": " + REVOKED_REFUSAL)
        output(refused=True, run=False, release=version, matrix='{"include":[]}', groups='{"include":[]}',
               registry_exists=exists)
        return
    candidates = [e for e in entries if version_key(e["version"]) < version_key(version)]
    if not candidates:
        raise ValueError("binding PR required: no signed predecessor")
    predecessor = max(candidates, key=lambda e: version_key(e["version"]))
    anchor, binding = bound_entry(predecessor)
    before = source(predecessor["version"], directory); after = source(version, directory)
    if before["commit"] != predecessor["source_commit"]:
        raise ValueError("signed predecessor tag SHA mismatch")
    proof = compare_sources(before, after)
    write(directory / "comparison.json", proof)
    from core_lane_bindings import REVIEWED_CORE_BINDINGS, provenance_name
    if version in REVIEWED_CORE_BINDINGS:
        # A binding no evidence lane would admit must not run: the lanes would be dropped silently and a
        # partial candidate handed to the owner gate. Any lane missing the anchor refuses (HAMCP-636 R1).
        missing = lanes_missing_anchor(version)
        if missing:
            write(directory / "refusal.json", {"reason": LANE_ANCHOR_REFUSAL, "lanes": missing})
            summary("Refused " + version + ": " + LANE_ANCHOR_REFUSAL + " — lanes without the reviewed anchor: "
                    + ", ".join(missing))
            output(refused=True, run=False, release=version, matrix='{"include":[]}', groups='{"include":[]}',
                   registry_exists=exists)
            return
        # A reviewed binding PR (HAMCP-489): the release is its own main anchor, pinned by its committed
        # fixture, which must equal the live source and image. Any disagreement refuses; never derived.
        fixture = read_json(ROOT / "tests/fixtures" / provenance_name(version))
        index, platforms, receipts = image_provenance(version, after["commit"])
        if (fixture["version"], fixture["source_commit"], fixture["source_tree"], fixture["source_archive_sha256"],
                fixture["image_index_digest"], fixture["architecture_manifests"]) != (
                version, after["commit"], after["tree"], after["archive_sha256"], index, platforms):
            raise ValueError("reviewed_binding_mismatch")
        ctx = new_context(version, {"binding": asdict(REVIEWED_CORE_BINDINGS[version]), "provenance": fixture},
                          predecessor["version"], "main")
        write(directory / "release.json", ctx); write(directory / "oci.json", receipts)
        write(directory / "baseline.json", predecessor)
        write(directory / "state.json", {"registry_exists": exists, "acceptance": False, "withhold": withhold})
        if withhold:
            summary(withhold_consequence(withhold))
        summary("Reviewed binding " + version + " (main) over " + predecessor["version"]
                + ("; pre-cutover: artifact only" if not exists else ""))
        row = matrix_row(ctx, "release")
        output(refused=False, run=True, release=version, matrix=json.dumps({"include": [row]}),
               groups=group_matrix([row], withhold), registry_exists=exists)
        return
    if not proof["inherited"]:
        summary(refusal_message(proof))
        output(refused=True, run=False, release=version, matrix='{"include":[]}', groups='{"include":[]}', registry_exists=exists)
        return
    index, platforms, receipts = image_provenance(version, after["commit"])
    provenance = {"entry_id": "core-" + version + "-" + index[7:15], "server_name": "home-assistant-core",
                  "version": version, "source_commit": after["commit"], "source_tree": after["tree"],
                  "source_archive_sha256": after["archive_sha256"], "image_index_digest": index,
                  "architecture_manifests": platforms}
    derived = derive_binding(binding, provenance, proof)
    ctx = new_context(anchor, derived, predecessor["version"], "derived", proof)
    write(directory / "release.json", ctx); write(directory / "oci.json", receipts)
    write(directory / "baseline.json", predecessor)
    write(directory / "state.json", {"registry_exists": exists, "acceptance": False, "withhold": withhold})
    if withhold:
        summary(withhold_consequence(withhold))
    summary("O3 inherits " + predecessor["version"] + " → " + version + ("; pre-cutover: artifact only" if not exists else ""))
    row = matrix_row(ctx, "release")
    output(refused=False, run=True, release=version, matrix=json.dumps({"include": [row]}),
           groups=group_matrix([row], withhold), registry_exists=exists)


def producer_name(case, group):
    return "core-evidence-group-" + case + "-" + group


def owned_names(value):
    return (isinstance(value, list) and value and value == sorted(set(value))
            and all(isinstance(v, str) and v for v in value))


def group_receipt_paths(receipts, case, withhold):
    """D8's fixed producer map. The seven lane groups come only from their own lane-groups
    artifact (exactly <group>.json and cleanup-<group>.json); the other groups only from this
    lanes run's top level. A wrong producer, a duplicate or any stray entry refuses.

    Every lane group's artifact must be present, in every mode (HAMCP-443 part C). The one
    exception is an owner-withheld group: prepare gives it no lane-groups row, so its artifact
    must be absent, and one that is present refuses."""
    run_groups = [name for name in groups() if name not in LANE_GROUPS]
    producers = {producer_name(case, name): name for name in LANE_GROUPS}
    allowed = {"cleanup.json"} | {name + ".json" for name in run_groups} | set(producers)
    present = {entry.name for entry in receipts.iterdir()}
    if present - allowed:
        raise ValueError("group receipt from an unmapped producer: " + ", ".join(sorted(present - allowed)))
    paths, cleanups = {}, {}
    for directory, name in producers.items():
        folder = receipts / directory
        paths[name] = folder / (name + ".json")
        if name in withhold:
            if directory in present:
                raise ValueError("withheld lane group has an artifact: " + name)
            continue  # assemble records the group as not passed
        if directory not in present:
            raise ValueError("lane-groups artifact missing: " + name)
        if not folder.is_dir() or folder.is_symlink() or {e.name for e in folder.iterdir()} != {
                name + ".json", "cleanup-" + name + ".json"}:
            raise ValueError("lane-groups artifact contents mismatch: " + name)
        cleanups[name] = folder / ("cleanup-" + name + ".json")
    for name in run_groups:
        paths[name] = receipts / (name + ".json")
    if any(path.is_symlink() for path in [*paths.values(), *cleanups.values(), receipts / "cleanup.json"]):
        raise ValueError("group receipt is not a regular file")
    return paths, cleanups


def owner_withhold(state):
    withhold = state["withhold"]
    if (not isinstance(withhold, list) or withhold != sorted(set(withhold))
            or not set(withhold) <= WITHHOLDABLE or (withhold and state["acceptance"])):
        raise ValueError("invalid owner withhold")
    return withhold


def withhold_consequence(withhold):
    profiles = [p for name in withhold for p in groups()[name]]
    return ("OWNER OVERRIDE: withheld " + ", ".join(withhold) + ". The signed release will lack "
            + ", ".join(profiles) + ", and every later automated candidate will lack it too, because "
            "automated evidence never adds a profile back. Only a manual signing restores it.")


def assemble(directory, receipts, case):
    ctx = context(); baseline = read_json(directory / "baseline.json")
    sha = os.environ["CORE_EVIDENCE_CONTEXT_SHA256"]
    state = read_json(directory / "state.json")
    if set(state) != {"registry_exists", "acceptance", "withhold"}:
        raise ValueError("preparation state mismatch")
    withhold = owner_withhold(state)
    paths, cleanups = group_receipt_paths(receipts, case, withhold)
    cleanup = read_json(receipts / "cleanup.json")
    if cleanup != {"clean": True, "run": ctx["run"], "context_sha256": sha}:
        raise ValueError("cleanup proof mismatch")
    for name, path in cleanups.items():
        proof = read_json(path)
        owned = proof.get("owned")
        if (set(proof) != {"clean", "run", "context_sha256", "group", "owned"} or proof["clean"] is not True
                or proof["run"] != ctx["run"] or proof["context_sha256"] != sha or proof["group"] != name
                or not isinstance(owned, dict) or set(owned) != {"containers", "networks"}
                or not all(owned_names(v) for v in owned.values())):
            raise ValueError("lane-group cleanup proof mismatch: " + name)
    results = {}; receipt_hashes = {}; unavailable = []
    for name in groups():
        path = paths[name]
        if not path.exists():
            results[name] = False
            continue
        r = read_json(path)
        if (r.get("model") != "core-evidence-group-v1" or r["run"] != ctx["run"]
                or r["context_sha256"] != sha
                or r["release"] != ctx["provenance"]["version"] or r["group"] != name
                or r["profiles"] != groups()[name] or type(r["passed"]) is not bool):
            raise ValueError("lane receipt binding mismatch")
        results[name] = r["passed"]; receipt_hashes[name] = digest(path.read_bytes())
        if r["passed"] is False and r.get("receipt") == {"failure_type": EXTERNAL_DEPENDENCY} and name not in withhold:
            unavailable.append(name)
    if unavailable:
        # D6: a FAILED run, raised before any candidate exists; select_release re-selects it.
        summary("FAILED: external dependency unavailable for " + ", ".join(unavailable)
                + "; no candidate. The next scheduled run retries this release.")
        raise ValueError("external dependency unavailable: " + ", ".join(unavailable))
    for name in withhold:
        results[name] = False
    refs = passing_subset(baseline["capabilities"], results)
    evidence = {"model": "core-automated-release-evidence-v1", "context": ctx,
                "predecessor_entry_sha256": digest(canonical(baseline)), "lane_groups": results,
                "receipt_sha256": receipt_hashes, "previous_capabilities": baseline["capabilities"],
                "selected_capabilities": refs, "owner_withheld": withhold,
                "withheld": [p["capability_id"] for p in baseline["capabilities"] if p not in refs]}
    if withhold:
        summary(withhold_consequence(withhold))
    if state["acceptance"] and refs != baseline["capabilities"]:
        raise ValueError("acceptance requires every exact signed profile reference in the predecessor entry")
    if not refs:
        raise ValueError("no passing profiles; no candidate")
    entry = {**baseline, **ctx["provenance"], "capabilities": refs,
             "evidence_sha256": digest(canonical(evidence))}
    if ctx["mode"] == "main" and ctx["predecessor"] != ctx["provenance"]["version"]:
        # A new reviewed anchor (HAMCP-489), in main mode or in acceptance of an unsigned current (HAMCP-656):
        # a reviewed name, never the predecessor's entry_id and never the fixture's disposable one.
        entry["entry_id"] = "ha-core-" + ctx["provenance"]["version"] + "-reviewed-v1"
    elif state["acceptance"]:
        # A renewal (signed current, or the fixture row): existing add renews the exact signed entry,
        # whose original entry_id is retained.
        entry["entry_id"] = baseline["entry_id"]
    out = receipts / "candidate"; out.mkdir()
    write(out / "entry.json", entry); write(out / "core-review-evidence.json", evidence)
    subprocess.run([sys.executable, str(ROOT / "scripts/prepare_core_release_registry.py"), "add",
        "--entry", str(out / "entry.json"), "--evidence", str(out / "core-review-evidence.json"),
        "--public-key", str(ROOT / "docs/evidence/hamcp222/core-public-key.txt"),
        "--previous", str(directory / "predecessor.json"), "--output", str(out / "core-candidate.json")], check=True)
    hashes = {"candidate_sha256": digest((out / "core-candidate.json").read_bytes()),
              "evidence_sha256": digest((out / "core-review-evidence.json").read_bytes())}
    write(out / "comparison.json", {"case": case, "selected": refs, "predecessor": baseline["capabilities"],
                                    "equal": refs == baseline["capabilities"], "run": ctx["run"], **hashes})
    summary(f"{case}: {len(refs)} selected; WITHHELD: " + (", ".join(evidence["withheld"]) or "none"))
    output(**hashes)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("command", choices=("prepare", "assemble", "refuse"))
    parser.add_argument("--directory", type=Path, required=True)
    parser.add_argument("--acceptance", action="store_true")
    parser.add_argument("--release", default="")
    parser.add_argument("--receipts", type=Path)
    parser.add_argument("--case", default="release")
    parser.add_argument("--withhold-groups", default=None)
    args = parser.parse_args()
    if args.withhold_groups is not None and args.command != "prepare":
        parser.error("--withhold-groups is a prepare input; assemble reads it from state.json")
    if args.command == "prepare":
        prepare(args.directory, args.acceptance, args.release or None, withhold_input(args.withhold_groups or ""))
    elif args.command == "refuse":
        fail_refusal(args.directory)
    else:
        assemble(args.directory, args.receipts, args.case)
