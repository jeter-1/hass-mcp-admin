"""HAMCP-878: a stand-in for a folder whose listing fails."""

from __future__ import annotations

import errno
import os

OPENING, MIDDLE, GONE = "at opening", "in the middle", "folder gone"


# What a damaged JSON file can hold; each one stops its reader differently.
DAMAGED = {
    "not JSON": b"{",
    "bad encoding": b"\xff\xfe",
    "nested too deep": b"[" * 100_000,
}


class CutOff:
    """One name of a real listing, and then the error; closed like a real one."""

    def __init__(self, listing, error):
        self.listing, self.error, self.given = listing, error, 0

    def __iter__(self):
        return self

    def __next__(self):
        entry = next(self.listing, None) if not self.given else None
        self.given += 1
        if entry is None:
            raise self.error()
        return entry

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.close()

    def close(self):
        self.listing.close()


class FailedListing:
    """``os.scandir`` that fails for one folder, after ``good`` good listings.

    ``bad`` says how often; without it each later listing fails too.
    ``number`` is the error of a folder that is there.
    """

    def __init__(self, folder, how, good=0, bad=None, number=errno.EIO):
        self.folder, self.how, self.good = os.fspath(folder), how, good
        self.number = number
        self.bad = bad
        self.scandir = os.scandir
        self.listings = self.failed = 0

    def __call__(self, path="."):
        if os.fspath(path) != self.folder:
            return self.scandir(path)
        self.listings += 1
        if self.listings <= self.good or self.failed == self.bad:
            return self.scandir(path)
        if self.how == MIDDLE:
            return CutOff(self.scandir(path), self.error)
        raise self.error()

    def error(self):
        self.failed += 1
        number = errno.ENOENT if self.how == GONE else self.number
        return OSError(number, os.strerror(number), self.folder)
