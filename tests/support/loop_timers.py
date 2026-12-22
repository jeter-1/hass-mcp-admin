"""Long loop timers a test cell scheduled, and which of them fired (HAMCP-784c).

An elapsed-time bound such as "classified in under 5 s" says that the code did
not wait for its operation deadline, but it measures the host as well. A cell
can say the same thing exactly: record the timers its event loop schedules and
assert that no long one fired. Code that waits out a deadline, a read timeout
or a long sleep fires that timer on every host. A correct cell finishes, and
cancels its long timers, before any of them is due.

The recorder is installed on the running loop, and each timer is attributed to
the cell whose context scheduled it (a context variable, which the cell's
child tasks inherit), so concurrent cells on one loop keep separate records.
Only timer-based waiting is visible: a blocking call in the loop thread is not.
"""

from __future__ import annotations

import asyncio
from contextlib import contextmanager
import contextvars


LONG_TIMER_SECONDS = 5.0
# ``call_later`` computes ``when`` from an earlier clock reading than the one
# below, so a timer of exactly the threshold reads slightly short.
_READING_SLACK = 0.001

_CELL: contextvars.ContextVar[list | None] = contextvars.ContextVar(
    "hamcp784_long_timers", default=None
)
_INSTALLED: dict[asyncio.AbstractEventLoop, list] = {}


def _install(loop: asyncio.AbstractEventLoop, min_delay: float) -> None:
    schedule = loop.call_at
    previous = loop.__dict__.get("call_at")

    def call_at(when, callback, *args, context=None):
        fired = (context or contextvars.copy_context()).get(_CELL)
        delay = when - loop.time()
        if fired is None or delay < min_delay - _READING_SLACK:
            return schedule(when, callback, *args, context=context)
        name = getattr(callback, "__qualname__", type(callback).__name__)

        def timer(*timer_args):
            fired.append((round(delay, 3), name))
            return callback(*timer_args)

        return schedule(when, timer, *args, context=context)

    loop.call_at = call_at
    _INSTALLED[loop] = [0, min_delay, previous]


@contextmanager
def long_timers_fired(min_delay: float = LONG_TIMER_SECONDS):
    """Yield a list of ``(delay, callback name)`` for each long timer that fired."""

    loop = asyncio.get_running_loop()
    state = _INSTALLED.get(loop)
    if state is None:
        _install(loop, min_delay)
        state = _INSTALLED[loop]
    elif state[1] != min_delay:
        raise RuntimeError("one long-timer threshold per loop")
    state[0] += 1
    fired: list = []
    token = _CELL.set(fired)
    try:
        yield fired
    finally:
        _CELL.reset(token)
        state[0] -= 1
        if state[0] == 0:
            del _INSTALLED[loop]
            if state[2] is None:
                del loop.call_at
            else:
                loop.call_at = state[2]
