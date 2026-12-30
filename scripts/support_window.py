"""Derive every compatibility CI matrix from ``ci/support-window.yaml``.

The support window names current, candidate and rollback slots for Core.
Pull-request runs cover current + candidate; every other event (nightly
schedule, workflow_dispatch, and the reusable release/publication gate) also
covers rollback. Nothing here reads or changes admission, registry or HOLD state.

Every Core slot must match its exact entry in the one reviewed binding list,
``scripts/core_lane_bindings.py``; a slot without one is refused before any
matrix is generated, so no row advertises coverage the executable path would
not run (contract amendment, Josh 2026-10-11). The window never supplies a
binding: rotating listed Cores edits only the window, and a brand-new Core is
first added to that list as one deliberate review step.

The candidate and rollback slots may be empty (``candidate: null``,
``rollback: null``); current is always required. Josh 2026-11-19, HAMCP-406
(D1: restore-first recovery), amends HAMCP-173, which allowed only an empty
candidate: recovery restores the pre-update state rather than running a rollback
lane. An empty slot creates and requires nothing (no lane, job or provenance),
and the distinct-version rule applies to the non-empty slots only. An empty slot
is an explicit ``null``; a missing slot key still refuses.

HAMCP-652 (release 2.21.0): the window has no ha-mcp slots any more, and the
strict-full lane starts no ha-mcp container. ``strict_full_matrix`` keeps the
exact-image lane of the Engineering image (the section 5.1 ``91_only``
configuration, whose name stays) as one active row on amd64 and one on arm64, in
every tier. A window that still declares ``ha_mcp`` or ``admission`` refuses.
"""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import re
import sys

import yaml

ROOT = Path(__file__).resolve().parent.parent
SCRIPTS = Path(__file__).resolve().parent
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))
import core_lane_bindings  # noqa: E402  (the one reviewed Core binding list)
WINDOW = "ci/support-window.yaml"
SLOTS = ("current", "candidate", "rollback")
TIERS = {"pr": ("current", "candidate"), "full": SLOTS}
# Alarmo acceptance (and the automation-baseline proof bound to it) follows every
# non-empty Core slot in the tier (HAMCP-159): current and candidate on pull
# requests, plus rollback in the full tier. Each slot is its own matrix job, and
# ``load`` has already refused any slot without a reviewed Core binding, so every
# advertised slot reaches the real-HA child contract that runs Alarmo.
ALARMO_SLOTS = SLOTS
# The Core candidate and rollback may each be explicitly empty (``null``): no
# Core lane, Alarmo job or provenance is then created or required for that slot.
# Josh 2026-11-19, HAMCP-406 (D1: restore-first recovery) added rollback.
OPTIONAL_CORE_SLOTS = frozenset({"candidate", "rollback"})
RUNNERS = {"amd64": "ubuntu-24.04", "arm64": "ubuntu-24.04-arm"}
CORE_IMAGE = "ghcr.io/home-assistant/home-assistant"
DIGEST = re.compile(r"sha256:[0-9a-f]{64}")
COMMIT = re.compile(r"[0-9a-f]{40}")
VERSION = re.compile(r"[0-9]{1,4}\.[0-9]{1,2}\.[0-9]{1,3}")
CORE_KEYS = {"version", "image_index_digest"}
# HAMCP-319 section 5.1: each configuration needs an exact-image lane on both
# architectures. The order is the matrix order and the manifest gate's contract.
# HAMCP-437 (release 2.9.0) keeps only 91_only; 85_only and side_by_side (with
# the beta.7 in-place rollback, HAMCP-405) are retired.
ADMISSION_CONFIGURATIONS = ("91_only",)
ADMISSION_ARCHITECTURES = ("amd64", "arm64")


class Refusal(ValueError):
    pass


def require(condition, category):
    if not condition:
        raise Refusal(category)


class UniqueKeyLoader(yaml.SafeLoader):
    pass


def _unique_mapping(loader, node, deep=False):
    keys = [loader.construct_object(key, deep=deep) for key, _ in node.value]
    require(len(keys) == len(set(keys)), "duplicate_key")
    return loader.construct_mapping(node, deep=deep)


UniqueKeyLoader.add_constructor(yaml.resolver.BaseResolver.DEFAULT_MAPPING_TAG, _unique_mapping)


def _root(root):
    """Resolve the repository root at call time (tests may point ROOT elsewhere)."""

    return ROOT if root is None else root


def load(root=None):
    root = _root(root)
    path = Path(root, WINDOW)
    require(path.is_file() and not path.is_symlink(), "window_unavailable")
    window = yaml.load(path.read_text(encoding="utf-8"), Loader=UniqueKeyLoader)
    require(isinstance(window, dict) and set(window) == {"schema_version", "core"}
            and window["schema_version"] == 1, "window_schema")
    slots = window["core"]
    require(isinstance(slots, dict) and set(slots) == set(SLOTS), "core_slots")
    versions = []
    for slot in SLOTS:
        entry = slots[slot]
        if entry is None and slot in OPTIONAL_CORE_SLOTS:
            continue
        require(isinstance(entry, dict) and set(entry) == CORE_KEYS, "core_" + slot + "_keys")
        require(isinstance(entry["version"], str) and VERSION.fullmatch(entry["version"]), "core_" + slot + "_version")
        require(isinstance(entry["image_index_digest"], str) and DIGEST.fullmatch(entry["image_index_digest"]),
                "core_" + slot + "_digest")
        versions.append(entry["version"])
    require(len(set(versions)) == len(versions), "core_slot_versions_not_distinct")
    for slot in core_slots(window, SLOTS):
        core = window["core"][slot]
        # The window never vouches for itself: every Core it names must already
        # have an exact lane binding in the reviewed list, or nothing (no matrix,
        # no Alarmo or baseline coverage) is generated for any slot.
        binding = core_lane_bindings.reviewed_lane_binding(core["version"])
        require(binding is not None, "core_" + slot + "_binding_unreviewed")
        require(binding.image_index_digest == core["image_index_digest"], "core_" + slot + "_binding_mismatch")
        fixture = Path(root, "tests/fixtures", core_lane_bindings.provenance_name(core["version"]))
        require(fixture.is_file(), "core_" + slot + "_lane_provenance_missing")
        entry = json.loads(fixture.read_text(encoding="utf-8"))
        require(entry.get("version") == core["version"]
                and entry.get("image_index_digest") == core["image_index_digest"], "core_" + slot + "_provenance_mismatch")
    return window


def core_slots(window, slots):
    """The non-empty Core slots among ``slots``, in order."""

    return tuple(slot for slot in slots if window["core"][slot] is not None)


def tier_for(event):
    """Pull requests run the PR tier; every other event fails toward the full window."""

    require(isinstance(event, str) and re.fullmatch(r"[a-z_]{1,64}", event), "event_invalid")
    return "pr" if event == "pull_request" else "full"


def core_lane_provenance(window, slot, root=None):
    """The slot's committed lane provenance; ``load`` already bound it to the pin."""

    version = window["core"][slot]["version"]
    path = Path(_root(root), "tests/fixtures", core_lane_bindings.provenance_name(version))
    entry = json.loads(path.read_text(encoding="utf-8"))
    require(entry.get("version") == version
            and entry.get("image_index_digest") == window["core"][slot]["image_index_digest"]
            and isinstance(entry.get("source_commit"), str) and COMMIT.fullmatch(entry["source_commit"])
            and isinstance(entry.get("source_archive_sha256"), str)
            and re.fullmatch(r"[0-9a-f]{64}", entry["source_archive_sha256"]),
            "core_" + slot + "_provenance_mismatch")
    return entry


def alarmo_slot(version, root=None):
    """Return the exact Alarmo-bearing Core slot for ``version``, or refuse.

    Exact string match against the window; no prefix, family or wildcard.
    """

    window = load(root)
    for slot in core_slots(window, ALARMO_SLOTS):
        core = window["core"][slot]
        if version == core["version"]:
            entry = core_lane_provenance(window, slot, root)
            return {"slot": slot, "version": version,
                    "lane": "ha-" + version.replace(".", "-"),
                    "image": f"{CORE_IMAGE}:{version}@{core['image_index_digest']}",
                    "image_index_digest": core["image_index_digest"],
                    "source_commit": entry["source_commit"],
                    "source_archive_sha256": entry["source_archive_sha256"],
                    "provenance": entry}
    raise Refusal("alarmo_core_not_in_window_slot")


def real_ha_matrix(window, tier, root=None):
    rows = []
    for slot in core_slots(window, TIERS[tier]):
        core = window["core"][slot]
        provenance = core_lane_provenance(window, slot, root)
        rows.append({
            "lane": "ha-" + core["version"].replace(".", "-"),
            "support_slot": slot,
            "ha_version": core["version"],
            "ha_image": f"{CORE_IMAGE}:{core['version']}@{core['image_index_digest']}",
            "core_source_commit": provenance["source_commit"],
            "core_source_sha256": provenance["source_archive_sha256"],
            "alarmo": slot in ALARMO_SLOTS,
        })
    return {"include": rows}


def strict_full_matrix():
    """The exact-image strict-full lane (section 5.1 ``91_only``): one active row per architecture."""

    return {"include": [{
        "configuration": configuration,
        "architecture": architecture,
        "runner": RUNNERS[architecture],
        "support_slot": "current",
        "state": "active",
        "dormant_reason": "",
    } for configuration in ADMISSION_CONFIGURATIONS for architecture in ADMISSION_ARCHITECTURES]}


def write_outputs(path, values):
    with Path(path).open("a", encoding="utf-8") as stream:
        for key, value in values.items():
            text = json.dumps(value, sort_keys=True, separators=(",", ":")) if not isinstance(value, str) else value
            require("\n" not in text, "output_newline")
            stream.write(f"{key}={text}\n")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--tier", choices=sorted(TIERS))
    parser.add_argument("--event", help="derive the tier from this event (default GITHUB_EVENT_NAME)")
    parser.add_argument("--github-output", type=Path)
    args = parser.parse_args()
    try:
        window = load()
        tier = args.tier or tier_for(args.event or os.environ.get("GITHUB_EVENT_NAME"))
        values = {"tier": tier, "real_ha": real_ha_matrix(window, tier), "strict_full": strict_full_matrix()}
        if args.github_output:
            write_outputs(args.github_output, values)
        print(json.dumps(values, sort_keys=True, indent=1))
    except (Refusal, OSError, ValueError, yaml.YAMLError) as exc:
        category = str(exc) if isinstance(exc, Refusal) else "window_unreadable"
        parser.exit(1, "Support window refused: " + category + "\n")


if __name__ == "__main__":
    main()
