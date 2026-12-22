"""A virtual loop clock for loopback-peer tests (HAMCP-784).

Installed on a running event loop, ``loop.time()`` returns a virtual reading
that real time never moves. It moves in one place only: when the loop has
nothing ready and would block in its selector until its next timer, and no
loopback byte is still in flight, the clock jumps to that timer. Every
``asyncio.sleep``, ``asyncio.timeout``, ``wait_for`` and aiohttp timeout that the
code under test arms from ``loop.time()`` then fires at its exact scheduled
reading, so a test can assert the bound arithmetic itself and a slow or loaded
runner changes no reading it asserts.

In flight means a byte written by one end of a loopback TCP pair and not yet
acknowledged by the other (Linux ``TIOCOUTQ``), or a socket the loop waits to
write that is not yet writable. While anything is in flight the selector waits
for real I/O and does not jump; ``SETTLE`` is only how often it looks, never a
bound a test asserts. A wait that stays in flight for ``STALL`` real seconds
fails the test loudly rather than jumping past bytes still on their way.

Executor threads are refused: a result computed on another thread could still
be on its way when the clock jumps. An idle loop with no timer and nothing in
flight would wait forever, so it fails the test instead.

Linux only (``TIOCOUTQ``), like the CI runners and scriptbox.
"""

from __future__ import annotations

import array
import fcntl
import math
import selectors
import termios
import time

SETTLE = 0.002
STALL = 5.0


class VirtualClockError(AssertionError):
    """The loop reached a state the virtual clock cannot advance through safely."""


def _unacknowledged(fd: int) -> int:
    buffer = array.array("i", [0])
    try:
        fcntl.ioctl(fd, termios.TIOCOUTQ, buffer, True)
    except OSError:
        return 0  # not a connected TCP socket (the listener, the loop's self-pipe)
    return buffer[0]


class _IdleSelector:
    def __init__(self, clock: "VirtualClock", inner: selectors.BaseSelector):
        self._clock = clock
        self._inner = inner

    def __getattr__(self, name):
        return getattr(self._inner, name)

    def _in_flight(self, ready) -> bool:
        writable = {key.fd for key, mask in ready if mask & selectors.EVENT_WRITE}
        for key in self._inner.get_map().values():
            if key.events & selectors.EVENT_WRITE and key.fd not in writable:
                return True
            if _unacknowledged(key.fd):
                return True
        return False

    def select(self, timeout=None):
        events = self._inner.select(0)
        if events or (timeout is not None and timeout <= 0):
            return events
        waited = 0.0
        while self._in_flight(events):
            if waited >= STALL:
                raise VirtualClockError(f"loopback bytes stayed in flight for {STALL} real seconds")
            started = time.monotonic()
            events = self._inner.select(SETTLE)
            if events:
                return events
            waited += time.monotonic() - started
        # A byte can arrive between the last poll and the in-flight check, so
        # poll once more before jumping past it.
        events = self._inner.select(0)
        if events:
            return events
        if timeout is None:
            raise VirtualClockError("the loop is idle with no timer and nothing in flight: it would wait forever")
        self._clock.advance(timeout)
        return []


class VirtualClock:
    """Install with ``VirtualClock(asyncio.get_running_loop())``; ``restore()`` before the loop closes."""

    def __init__(self, loop):
        self.loop = loop
        self.now = float(math.ceil(loop.time()))
        self.jumps = 0
        self._selector = loop._selector
        loop._selector = _IdleSelector(self, self._selector)
        loop.time = self.time
        loop.run_in_executor = self._refuse_executor

    def time(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds
        self.jumps += 1

    def _refuse_executor(self, *_args, **_kwargs):
        raise VirtualClockError("a virtual-clock test used an executor thread")

    def restore(self) -> None:
        self.loop._selector = self._selector
        for name in ("time", "run_in_executor"):
            self.loop.__dict__.pop(name, None)
