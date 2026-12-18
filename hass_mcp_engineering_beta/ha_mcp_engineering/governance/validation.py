"""Automation schema and persistence-safety validation."""

from __future__ import annotations

import re
from typing import Any

from .. import secret_set


AUTOMATION_ID = re.compile(r"^[A-Za-z0-9_-]{1,128}$")
SENSITIVE_KEYS = set(secret_set.KEY_WORDS)
# The top-level fields every shipped writer accepted before HAMCP-419.  Frozen:
# persisted validation-failed records are recognized by re-running validation
# with exactly this set, so their recorded error text never changes.
HISTORICAL_AUTOMATION_CONFIGURATION_FIELDS = frozenset(
    {
        "action",
        "actions",
        "alias",
        "category",
        "condition",
        "conditions",
        "description",
        "id",
        "max",
        "max_exceeded",
        "mode",
        "trace",
        "trigger",
        "triggers",
        "trigger_variables",
        "use_blueprint",
        "variables",
    }
)
# HAMCP-419 (E052): Home Assistant 2026.7.2 accepts a boolean
# ``initial_state`` (automation/config.py) and stores the submitted item raw.
AUTOMATION_CONFIGURATION_FIELDS = HISTORICAL_AUTOMATION_CONFIGURATION_FIELDS | {
    "initial_state"
}
READ_ONLY_REGISTRY_METADATA_WARNING = (
    "category is read-only registry metadata; this configuration operation "
    "preserves it and does not include it in the Home Assistant config write"
)


def validate_automation(
    automation_id: str,
    proposed: Any,
    *,
    configuration_fields: frozenset[str] = AUTOMATION_CONFIGURATION_FIELDS,
) -> tuple[bool, list[str], list[str]]:
    errors: list[str] = []
    warnings: list[str] = []
    if not AUTOMATION_ID.fullmatch(automation_id or ""):
        errors.append("automation_id must contain only letters, numbers, underscores, or hyphens")
    if not isinstance(proposed, dict):
        errors.append("proposed_config must be an object")
        return False, errors, warnings
    if any(not isinstance(key, str) for key in proposed):
        errors.append("automation configuration keys must be strings")
    else:
        unknown = sorted(set(proposed) - configuration_fields)
        if unknown:
            errors.append(
                "automation config contains unsupported fields: "
                + ", ".join(unknown)
            )
    if "category" in proposed:
        category = proposed["category"]
        if category is not None and not (
            isinstance(category, str)
            and category
            and category == category.strip()
            and len(category) <= 128
        ):
            errors.append(
                "automation category metadata must be null or a non-empty "
                "string of at most 128 characters"
            )
        else:
            warnings.append(READ_ONLY_REGISTRY_METADATA_WARNING)
    if not any(key in proposed for key in ("trigger", "triggers", "use_blueprint")):
        errors.append("automation config requires trigger/triggers or use_blueprint")
    if not any(key in proposed for key in ("action", "actions", "use_blueprint")):
        errors.append("automation config requires action/actions or use_blueprint")
    if (
        "initial_state" in configuration_fields
        and "initial_state" in proposed
        and not isinstance(proposed["initial_state"], bool)
    ):
        errors.append("automation initial_state must be a boolean")
    if "mode" in proposed and proposed["mode"] not in {"single", "restart", "queued", "parallel"}:
        errors.append("automation mode must be single, restart, queued, or parallel")
    if any(key.lower() in SENSITIVE_KEYS for key in _keys(proposed)):
        errors.append("secret-bearing or webhook fields cannot be persisted in a change plan")
    if any(
        isinstance(value, str)
        and ("/mcp/" in value.lower() or ("/mcp" in value.lower() and value.startswith(("http://", "https://"))))
        for value in _values(proposed)
    ):
        errors.append("authenticated MCP URLs cannot be persisted in a change plan")
    if "id" in proposed and str(proposed["id"]) != automation_id:
        errors.append("proposed config id must match target automation_id")
    return not errors, errors, warnings


def sanitize_context(
    context: dict[str, Any] | None, sensitive_values: tuple[str, ...] = ()
) -> dict[str, Any]:
    if not context:
        return {}
    # HAMCP-726: every screen also sees the process-wide known-secret set.
    sensitive_values = secret_set.union(tuple(sensitive_values))
    safe: dict[str, Any] = {}
    withheld: set[str] = set()
    for key, value in context.items():
        if str(key).lower() in SENSITIVE_KEYS:
            continue
        if isinstance(value, (str, int, float, bool)) or value is None:
            if isinstance(value, str) and any(
                secret and secret in value for secret in sensitive_values
            ):
                continue
            safe_key = str(key)[:64]
            if safe_key in withheld:
                continue
            if safe_key in safe:
                # HAMCP-790 class (R-S1-6): keys that read alike once cut
                # would keep only the last entry. The whole group is
                # withheld, and a later key that reads alike stays out.
                del safe[safe_key]
                withheld.add(safe_key)
                continue
            safe[safe_key] = value[:256] if isinstance(value, str) else value
    return safe


def _keys(value: Any):
    if isinstance(value, dict):
        for key, item in value.items():
            yield str(key)
            yield from _keys(item)
    elif isinstance(value, list):
        for item in value:
            yield from _keys(item)


def _values(value: Any):
    yield value
    if isinstance(value, dict):
        for item in value.values():
            yield from _values(item)
    elif isinstance(value, list):
        for item in value:
            yield from _values(item)
