"""Deterministic work and time for budget tests (HAMCP-784c).

A wall-clock or thread-CPU bound measures the host as much as the code. These
helpers give the same tests exact, host-independent numbers instead.

``package_steps`` counts the ``sys.monitoring`` JUMP and PY_START events
that one synchronous call runs in the Engineering package: every loop
iteration jumps back and every Python call starts a frame, so the count grows
with any repeated work the package does in Python. It is exact and
repeatable, so a test can hold work to arithmetic: a linear scan gives the
same count difference for each equal step in input size, and a quadratic one
does not. (JUMP, not LINE: the same proof at about a fifth of the overhead.)
It cannot see work done inside C code (a regular expression, a ``str``
method), which runs no Python; a bound on such work needs its own test.

``VirtualLoop`` is an event loop whose ``time()`` is virtual: when nothing is
ready, it advances to the next timer instead of sleeping, so ``asyncio.sleep``
and ``asyncio.timeout`` cost no real time and every duration measured with
``loop.time`` is exact. Code under test must read its clock from
``loop.time`` (inject it), and must not wait on a thread while a timer is
pending: the loop would jump to that timer first.
"""

from __future__ import annotations

import asyncio
from pathlib import Path
import sys


PACKAGE = Path(__file__).resolve().parents[2] / "hass_mcp_engineering_beta" / "ha_mcp_engineering"


def package_steps(function, *args, **kwargs):
    """``(function(*args, **kwargs), JUMP and PY_START events it ran in the package)``."""
    monitoring = sys.monitoring
    free = [tool for tool in range(6) if monitoring.get_tool(tool) is None]
    if not free:
        raise RuntimeError("no free sys.monitoring tool id")
    tool = free[0]
    root = str(PACKAGE)
    count = 0
    inside: dict[object, bool] = {}

    def step(code, *_offsets):
        nonlocal count
        hit = inside.get(code)
        if hit is None:
            hit = inside[code] = code.co_filename.startswith(root)
        if not hit:
            return monitoring.DISABLE
        count += 1
        return None

    monitoring.use_tool_id(tool, "hamcp784-work-count")
    try:
        for event in (monitoring.events.JUMP, monitoring.events.PY_START):
            monitoring.register_callback(tool, event, step)
        monitoring.set_events(tool, monitoring.events.JUMP | monitoring.events.PY_START)
        try:
            result = function(*args, **kwargs)
        finally:
            monitoring.set_events(tool, 0)
            for event in (monitoring.events.JUMP, monitoring.events.PY_START):
                monitoring.register_callback(tool, event, None)
    finally:
        monitoring.free_tool_id(tool)
    return result, count


class VirtualLoop(asyncio.SelectorEventLoop):
    """Timers advance virtual time instead of sleeping; I/O stays real."""

    def __init__(self):
        super().__init__()
        self.virtual_now = 0.0
        real_select = self._selector.select

        def select(timeout=None):
            events = real_select(0)
            if not events and timeout is None:
                return real_select(None)  # no timer to advance to: wait for real I/O
            if not events and timeout:
                self.virtual_now += timeout
            return events

        self._selector.select = select

    def time(self):
        return self.virtual_now


def run_virtual(main):
    """Run ``main()`` (a coroutine function) on a fresh ``VirtualLoop``."""
    with asyncio.Runner(loop_factory=VirtualLoop) as runner:
        return runner.run(main())
