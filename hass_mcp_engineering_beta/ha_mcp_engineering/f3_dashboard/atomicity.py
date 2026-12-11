"""Dashboard concurrency decision derived from exact source and operator policy."""

from __future__ import annotations

from copy import deepcopy
from dataclasses import dataclass
from typing import Any

from .constants import (
    ATOMICITY_MODEL,
    NATIVE_SETTER_ARGUMENTS,
    NATIVE_SETTER_COMMAND,
)
from .errors import AtomicityGateError
from .json_codec import engineering_sha256
from .models import AtomicityDecision, AtomicityStatus


def assess_atomicity(core_release: str) -> AtomicityDecision:
    """Return the explicit bounded non-atomic operator-policy decision.

    HAMCP-641: the save is Core's own ``lovelace/config/save``.  It takes no
    expected hash, so the Engineering preread/preflight check and the save are
    separate awaited calls and a concurrent editor can still be overwritten.
    """

    if not isinstance(core_release, str) or not core_release:
        raise AtomicityGateError("Unknown Core release cannot satisfy atomicity")
    reasons = (
        "engineering_hash_check_and_save_are_separate_awaited_calls",
        "home_assistant_lovelace_save_accepts_no_expected_hash",
        "home_assistant_lovelace_save_has_no_transaction_or_receipt",
        "engineering_lock_cannot_exclude_ui_integrations_or_other_clients",
        "post_write_readback_cannot_detect_an_overwritten_external_edit",
    )
    source_evidence = {
        "model": ATOMICITY_MODEL,
        "home_assistant_version": core_release,
        "home_assistant_command": NATIVE_SETTER_COMMAND,
        "home_assistant_arguments": list(NATIVE_SETTER_ARGUMENTS),
        "reason_codes": [
            *reasons,
            "residual_concurrent_editor_risk_explicitly_accepted",
        ],
    }
    return AtomicityDecision(
        model=ATOMICITY_MODEL,
        status=AtomicityStatus.OPERATOR_ACCEPTED_NON_ATOMIC,
        mechanism="explicit_home_operator_policy_with_immediate_conflict_check",
        reason_codes=(*reasons, "residual_concurrent_editor_risk_explicitly_accepted"),
        exact_upstream_release=core_release,
        home_assistant_release=core_release,
        source_evidence_sha256=engineering_sha256(source_evidence),
    )


def require_executable_atomicity(decision: AtomicityDecision) -> None:
    if decision.status not in {
        AtomicityStatus.OPERATOR_ACCEPTED_NON_ATOMIC,
        AtomicityStatus.PROVEN_ATOMIC,
        AtomicityStatus.AUTHORITATIVE_WRITER_EXCLUSION,
    }:
        raise AtomicityGateError(
            "Executable dashboard writes require atomicity, writer exclusion, "
            "or the explicit bounded home-operator policy"
        )


@dataclass(frozen=True)
class NonAtomicInterleavingResult:
    phase: str
    conflict_rejected_before_save: bool
    modeled_setter_saved: bool
    external_write_overwritten: bool
    readback_detects_overwrite: bool
    final_configuration: dict[str, Any]
    setter_invocation_count: int = 0
    fixture_mutation_count: int = 0


def simulate_non_atomic_interleaving(
    *,
    approved_preread: dict[str, Any],
    approved_result: dict[str, Any],
    external_result: dict[str, Any],
    phase: str,
) -> NonAtomicInterleavingResult:
    """Model the separate Engineering read/check then Core save sequence."""

    preread_snapshot = deepcopy(approved_preread)
    approved_snapshot = deepcopy(approved_result)
    external_snapshot = deepcopy(external_result)
    current = preread_snapshot
    if phase == "before_preflight":
        current = external_snapshot
        return NonAtomicInterleavingResult(
            phase, True, False, False, False, current
        )
    if phase == "after_preflight_before_hash_check":
        current = external_snapshot
    hash_check_matches = engineering_sha256(current) == engineering_sha256(
        preread_snapshot
    )
    if not hash_check_matches:
        return NonAtomicInterleavingResult(
            phase, True, False, False, False, current
        )
    if phase == "during_hash_check_save_gap":
        current = external_snapshot
        current = approved_snapshot
        return NonAtomicInterleavingResult(
            phase, False, True, True, False, current
        )
    current = approved_snapshot
    if phase == "immediately_after_save":
        current = external_snapshot
        return NonAtomicInterleavingResult(
            phase, False, True, False, True, current
        )
    if phase != "unchanged":
        raise AtomicityGateError("Unknown atomicity interleaving phase")
    return NonAtomicInterleavingResult(
        phase, False, True, False, False, current
    )
