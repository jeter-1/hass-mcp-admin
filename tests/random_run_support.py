"""Deterministic absence checks over output that carries random runs (HAMCP-661).

A test that proves a short value (an id, a code, a fragment) is absent from
serialized output must not fail when the value appears by chance inside a
digest, a uuid or a timestamp that differs per run. HAMCP-562 introduced the
masking for one module; this is the shared form. The mask covers only whole
runs of exactly 64 or 32 hex and ISO timestamps, so a value glued onto a digest
makes a longer run and still counts, and a real leak outside a random run is
still found.
"""

from __future__ import annotations

import re


RANDOM_RUN = re.compile(
    r"(?<![0-9a-fA-F])(?:[0-9a-fA-F]{64}|[0-9a-fA-F]{32})(?![0-9a-fA-F])"
    r"|\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d+)?(?:[+-]\d{2}:\d{2}|Z)?"
)


def masked(text):
    """``text`` (or UTF-8 bytes) with every random run replaced by ``#``."""

    if isinstance(text, bytes):
        text = text.decode("utf-8")
    return RANDOM_RUN.sub("#", text)


def absent(needle, text):
    """True when ``needle`` is not in ``text`` outside the random runs."""

    return needle not in masked(text)
