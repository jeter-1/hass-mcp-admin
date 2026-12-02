"""Drain a gateway rate-limit bucket so it stays empty (HAMCP-587).

``TokenBucket.allow()`` refills from the time since ``last``. Setting only
``tokens = 0`` leaves ``last`` in the past, so a slow host can refill a token
before the next request and turn an expected 429 into a 200. ``drain`` also
moves ``last`` ahead of the clock, so the bucket stays empty for ``hold``
seconds of real time.
"""

from __future__ import annotations

import time

HOLD_SECONDS = 3600.0


def drain(bucket, *, hold: float = HOLD_SECONDS):
    """Empty ``bucket`` and keep it empty for ``hold`` seconds."""

    bucket.tokens = 0
    bucket.last = time.monotonic() + hold
    return bucket
