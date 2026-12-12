"""HAMCP-712: a config-entry reload's lock key is canonical for Core's ids.

Core mints config entry ids as 26 upper-case Crockford characters (measured
on a real Core 2026.12.0 by the HAMCP-697 lane), and the lock namespace is
lower-case only.  The lock request, the manual-review hold key and the legacy
conflict key must name the same lower-case key, and keys already lower-case
must stay byte-identical.  Offline and synthetic.
"""
from __future__ import annotations

from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "hass_mcp_engineering_beta"))

from ha_mcp_engineering.f3.contracts import LockMode  # noqa: E402
from ha_mcp_engineering.f3.models import validate_lock_key  # noqa: E402
from ha_mcp_engineering.f3.operational_models import (  # noqa: E402
    CONTROLLED_RELOAD,
    RESTART_ADDON,
    operational_escalation_policy,
    provider_arguments,
)
from ha_mcp_engineering.f3_runtime.runtime import F3RuntimeIntegration  # noqa: E402
from tests.f3_operational_fixtures import make_context, prepare_context  # noqa: E402

# Synthetic ids in Core's two shapes: a ULID and a legacy uuid hex.
ULID = "01KC4Z07BY79KA1307SR9X4MV3"
HEX_ID = "0123456789abcdef0123456789abcdef"


def legacy_modes(plan):
    """The legacy conflict path's key map for one stored plan."""

    stub = SimpleNamespace(_merge_lock_mode=F3RuntimeIntegration._merge_lock_mode)
    return F3RuntimeIntegration._legacy_plan_lock_modes(stub, plan, ())


class ReloadLockKeyCase(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)

    def tearDown(self):
        self._tmp.cleanup()

    async def locks_for(self, target_id):
        context = make_context(
            self.root / target_id, CONTROLLED_RELOAD, target_id=target_id
        )
        prepared = await prepare_context(context)
        requests = {
            item.key: item for item in context.adapter.lock_requests(prepared)
        }
        return context, prepared, requests

    async def test_upper_case_entry_id_prepares_with_a_canonical_key(self):
        _, _, requests = await self.locks_for(ULID)
        key = f"reload:{ULID.lower()}"
        self.assertEqual(requests[key].mode, LockMode.EXCLUSIVE)
        self.assertNotIn(f"reload:{ULID}", requests)
        for item in requests:
            self.assertEqual(validate_lock_key(item), item)

    async def test_hold_key_equals_the_lock_key(self):
        _, prepared, requests = await self.locks_for(ULID)
        key = f"reload:{ULID.lower()}"
        self.assertEqual(prepared.selective_hold_keys, (key,))
        self.assertTrue(set(prepared.selective_hold_keys) <= set(requests))
        self.assertEqual(
            operational_escalation_policy(CONTROLLED_RELOAD, ULID)[0], (key,)
        )

    async def test_legacy_conflict_path_names_the_same_key(self):
        context, _, requests = await self.locks_for(ULID)
        modes = legacy_modes(context.plan)
        key = f"reload:{ULID.lower()}"
        self.assertEqual(modes[key], LockMode.EXCLUSIVE)
        self.assertEqual(modes[key], requests[key].mode)
        self.assertNotIn(f"reload:{ULID}", modes)

    async def test_keys_match_across_case(self):
        _, upper_prepared, upper = await self.locks_for(ULID)
        _, lower_prepared, lower = await self.locks_for(ULID.lower())
        self.assertEqual(set(upper), set(lower))
        self.assertEqual(
            upper_prepared.selective_hold_keys, lower_prepared.selective_hold_keys
        )

    async def test_lower_case_keys_stay_byte_identical(self):
        # Persisted records carry these keys; their hashes must not move.
        for target_id in (HEX_ID, "automation", "script"):
            with self.subTest(target_id=target_id):
                context, prepared, requests = await self.locks_for(target_id)
                key = f"reload:{target_id}"
                self.assertIn(key, requests)
                self.assertEqual(prepared.selective_hold_keys, (key,))
                self.assertEqual(legacy_modes(context.plan)[key], LockMode.EXCLUSIVE)

    async def test_the_provider_still_receives_the_exact_entry_id(self):
        # Only the lock namespace folds case; Core gets Core's own id.
        self.assertEqual(
            provider_arguments(CONTROLLED_RELOAD, ULID, ""), {"entry_id": ULID}
        )

    def test_invalid_reload_targets_are_still_refused(self):
        for target_id in ("Automation", "light", "0123456789abcdefABC", "01KC4Z07BY79KA1307SR9X4M-3"):
            with self.subTest(target_id=target_id):
                with self.assertRaises(ValueError):
                    operational_escalation_policy(CONTROLLED_RELOAD, target_id)


class AddonKeysAreLowerCaseByConstruction(unittest.IsolatedAsyncioTestCase):
    """operational_locks.py addon:{target_id}: the slug gate admits lower case only."""

    def test_upper_case_addon_slug_is_refused_before_any_key(self):
        for slug in ("Local_Example", "LOCAL", "local_Example"):
            with self.subTest(slug=slug):
                with self.assertRaises(ValueError):
                    operational_escalation_policy(RESTART_ADDON, slug)
                with self.assertRaises(ValueError):
                    provider_arguments(RESTART_ADDON, slug, "")

    async def test_addon_restart_keys_are_canonical(self):
        with tempfile.TemporaryDirectory() as tmp:
            context = make_context(Path(tmp), RESTART_ADDON)
            prepared = await prepare_context(context)
            keys = [item.key for item in context.adapter.lock_requests(prepared)]
        self.assertIn("addon:local_example", keys)
        for key in keys:
            self.assertEqual(validate_lock_key(key), key)


if __name__ == "__main__":
    unittest.main()
