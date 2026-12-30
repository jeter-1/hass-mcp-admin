"""Derive the CI lane matrices exactly as ``prepare_exact_image_matrix`` does.

CI computes the real-HA and strict-full matrices from ``ci/support-window.yaml``
with ``scripts/support_window.py`` (HAMCP-437 retired the gateway and add-on
runtime lanes, HAMCP-652 the ha-mcp slots). Tests use these helpers instead of
hard-coding rows in ``.github/workflows/ci.yml``.
Offline only.
"""

from __future__ import annotations

from functools import lru_cache
import importlib.util
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
WORKFLOW = ROOT / ".github/workflows/ci.yml"
MATRIX_JOB = "prepare_exact_image_matrix"
# Events and the tier GitHub delivers for them (workflow_call inherits the
# caller's event, so publication callers arrive as push/workflow_run).
PR_EVENT = "pull_request"
FULL_EVENTS = ("schedule", "workflow_dispatch", "push", "workflow_run")


@lru_cache(maxsize=None)
def support_window():
    spec = importlib.util.spec_from_file_location(
        "support_window_under_test", ROOT / "scripts/support_window.py"
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def matrices(tier):
    """Return the {'real_ha', 'strict_full'} matrices for ``tier``."""

    module = support_window()
    window = module.load(ROOT)
    return {
        "real_ha": module.real_ha_matrix(window, tier),
        "strict_full": module.strict_full_matrix(),
    }


def rows(kind, tier):
    return matrices(tier)[kind]["include"]


def tier_for(event):
    return support_window().tier_for(event)
