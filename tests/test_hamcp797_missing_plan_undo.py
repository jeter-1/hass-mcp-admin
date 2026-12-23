"""HAMCP-797 fixture: the governed undo fixture without its tests."""

from __future__ import annotations

import unittest

from tests import test_hamcp135_governed_rollback as rollback


class _Undo(rollback.RollbackTests):
    """The governed undo fixture without its tests."""


for _name in dir(_Undo):
    if _name.startswith("test_"):
        setattr(_Undo, _name, None)


if __name__ == "__main__":
    unittest.main()
