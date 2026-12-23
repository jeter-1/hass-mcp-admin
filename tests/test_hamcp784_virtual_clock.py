"""HAMCP-784: the virtual clocks' own guards (tests/support)."""

from __future__ import annotations

from pathlib import Path
import selectors
import socket
import sys
import threading
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))

from support.virtual_clock import VirtualClockError, _IdleSelector  # noqa: E402
from support.work_count import VirtualLoop  # noqa: E402


class Selector:
    """Answers each poll from a script; no file descriptor is registered."""

    def __init__(self, *polls):
        self.polls = list(polls)

    def select(self, timeout=None):
        return self.polls.pop(0) if self.polls else []

    def get_map(self):
        return {}


class Clock:
    def __init__(self):
        self.jumps = []

    def advance(self, seconds):
        self.jumps.append(seconds)


class IdleSelectorTests(unittest.TestCase):
    def test_a_byte_that_lands_after_the_first_poll_is_returned_without_a_jump(self):
        ready, clock = [("key", selectors.EVENT_READ)], Clock()
        self.assertEqual(_IdleSelector(clock, Selector([], ready)).select(1.0), ready)
        self.assertEqual(clock.jumps, [])

    def test_an_idle_loop_jumps_to_its_timer(self):
        clock = Clock()
        self.assertEqual(_IdleSelector(clock, Selector()).select(1.0), [])
        self.assertEqual(clock.jumps, [1.0])

    def test_an_idle_loop_with_no_timer_fails(self):
        with self.assertRaises(VirtualClockError):
            _IdleSelector(Clock(), Selector()).select(None)


class VirtualLoopTests(unittest.TestCase):
    def test_with_no_timer_the_loop_waits_for_io(self):
        loop = VirtualLoop()
        self.addCleanup(loop.close)
        reader, writer = socket.socketpair()
        self.addCleanup(reader.close)
        self.addCleanup(writer.close)
        loop._selector.register(reader, selectors.EVENT_READ)
        later = threading.Timer(0.05, writer.send, (b"x",))
        later.start()
        self.addCleanup(later.join)
        self.assertTrue(loop._selector.select(None))
        self.assertEqual(loop.time(), 0.0)


if __name__ == "__main__":
    unittest.main()
