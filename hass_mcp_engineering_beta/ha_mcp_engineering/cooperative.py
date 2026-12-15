"""The shared end of a cooperative slice (HAMCP-738 D1a, D2).

A leaf module: it imports nothing from this package, so both
``governance/service.py`` and ``f3_runtime`` can import it without a cycle
(service imports f3_runtime).
"""

from __future__ import annotations

import asyncio


async def yield_to_due_work() -> None:
    """End one cooperative slice.

    The slice resumes from a zero-delay timer, not from ``sleep(0)``. The
    loop polls I/O and runs the timers that came due during the slice in the
    same iteration as this timer, which was scheduled after them, so any
    task they wake is queued ahead of this one. The order does not depend on
    how many loop steps a wakeup takes.
    """

    loop = asyncio.get_running_loop()
    hop = loop.create_future()
    timer = loop.call_later(0, end_hop, hop)
    try:
        await hop
    finally:
        timer.cancel()


def end_hop(hop: asyncio.Future[None]) -> None:
    if not hop.done():
        hop.set_result(None)
