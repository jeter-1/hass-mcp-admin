"""Bounded sanitation of whole Home Assistant inventories (HAMCP-818).

Each mapping row (any ``Mapping``, as the sanitizer accepts) is projected to
the keys its consumer reads before it reaches the sanitizer, and the rows are
sanitized in fixed slices with a cooperative hop between slices, so one large
inventory never holds the event loop for the whole walk. Every row is kept,
in order; a non-mapping row is passed through unchanged for the caller to skip
as before.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from typing import Any

from .cooperative import yield_to_due_work
from .sanitization import sanitize_untrusted_data

INVENTORY_SLICE_ROWS = 250


def keep_keys(keys: tuple[str, ...]) -> Callable[[Mapping], dict]:
    """Return a projection that keeps only ``keys`` that are present."""

    def project(row: Mapping) -> dict:
        return {key: row[key] for key in keys if key in row}

    return project


async def sanitized_slices(
    rows: Sequence[Any],
    project: Callable[[Mapping], Any],
    *,
    known_secrets: tuple[Any, ...],
    max_string: int,
    label: str,
) -> list[Any]:
    """Project and sanitize ``rows`` slice by slice; fail closed as one read."""

    output: list[Any] = []
    for start in range(0, len(rows), INVENTORY_SLICE_ROWS):
        if start:
            await yield_to_due_work()
        projected = [
            project(item) if isinstance(item, Mapping) else item
            for item in rows[start:start + INVENTORY_SLICE_ROWS]
        ]
        safe = sanitize_untrusted_data(projected, known_secrets=known_secrets, max_string=max_string)
        if safe.failed_closed or not isinstance(safe.value, list):
            raise TypeError(f"{label} inventory sanitation failed")
        output.extend(safe.value)
    return output
