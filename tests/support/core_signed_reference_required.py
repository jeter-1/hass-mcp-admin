"""Run a test class in the regime where a signed reference is required.

Core admission has two paths: capability checks admit a Core version whose
fresh authenticated observations pass, and a profile listed in
`CAPABILITY_CHECK_EXCLUSIONS` is admitted only by an exact signed reference
(the mechanism for a profile whose observation cannot verify its contract).
The exclusion set is empty in production. The historical-sequence tests keep
pinning the signed-reference path itself (itemization counts, selection
binding, retirement on a registry change, denial precedence), so they run with
every runtime profile excluded. The capability-check path is covered by
tests/test_core_capability_admission.py.
"""
from unittest.mock import patch

from ha_mcp_engineering.ha_core_readmission import registry as _registry
from ha_mcp_engineering.ha_core_readmission.profiles import CORE_RUNTIME_CAPABILITY_PROFILES


def signed_reference_patch():
    """A patch (context manager) that excludes every runtime profile."""
    return patch.object(
        _registry, "CAPABILITY_CHECK_EXCLUSIONS",
        frozenset(profile.capability_id for profile in CORE_RUNTIME_CAPABILITY_PROFILES),
    )


def signed_reference_required(target):
    """Class or method decorator: every runtime profile needs an exact signed reference."""
    return signed_reference_patch()(target)
