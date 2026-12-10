"""HAMCP-641 (D65): the F3 registry binds the native dashboard save closed.

The dashboard entry moves to native values (Core shared dependency lock,
code-owned closed contract, no release pin, direct Home Assistant protocol).
These tests prove the binding is as tight as the old release registry bound
the ha-mcp path: every mismatched combination is refused, and no other
registry entry's validation changed.  Synthetic stubs only; nothing is sent.
"""

from __future__ import annotations

import dataclasses
from pathlib import Path
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "hass_mcp_engineering_beta"), str(ROOT)]

from ha_mcp_engineering.f3_runtime import registry as reg  # noqa: E402

NATIVE_LOCK = "home_assistant_core_shared_dependency"


class _Caps:
    def __init__(self, adapter_id, operations):
        self.contract_model = reg.F3_ADAPTER_CONTRACT_MODEL
        self.adapter_id = adapter_id
        self.supported_operations = tuple(operations)


class _Stub:
    def __init__(self, adapter_id, operations):
        self.capabilities = _Caps(adapter_id, operations)


def _build():
    configuration = {}
    for item in (
        *reg.CONFIGURATION_REGISTRATIONS,
        reg.ENTITY_METADATA_REGISTRATION,
        *reg.AVAILABILITY_EXPOSURE_REGISTRATIONS,
        *reg.LABEL_REGISTRATIONS,
        *reg.CONFIGURATION_DELETE_REGISTRATIONS,
        reg.HELPER_OPTIONS_REGISTRATION,
        reg.DASHBOARD_METADATA_REGISTRATION,
        reg.SCENE_CONFIGURATION_REGISTRATION,
        reg.SCENE_CREATE_REGISTRATION,
    ):
        configuration[item[0]] = _Stub("configuration_operation", [item[0]])
    for capability in reg._CREATED_OBJECT_DELETE_BINDINGS:
        configuration[capability] = _Stub("configuration_operation", [capability])
    operations = [
        item[1] for item in reg.OPERATIONAL_REGISTRATIONS
    ] + [reg.HELPER_STATE_REGISTRATION[1], reg.INPUT_SELECT_REGISTRATION[1]]
    operational = _Stub("operational_administration", operations)
    dashboard = _Stub("dashboard_update", [reg.DASHBOARD_REGISTRATION[1]])
    return reg.ClosedAdapterRegistry.build(
        configuration_adapters=configuration,
        operational_adapter=operational,
        dashboard_adapter=dashboard,
    )


class NativeDashboardRegistration(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        try:
            cls.registry = _build()
        except Exception as error:  # surfaced as a failing test, not a skip
            cls.build_error = error
            cls.registry = None

    def setUp(self) -> None:
        self.assertIsNotNone(
            self.registry, getattr(type(self), "build_error", None)
        )

    def _entry(self):
        return self.registry.entry(reg.DASHBOARD_REGISTRATION[0])

    def _rebuild(self, **changes):
        entries = [
            dataclasses.replace(entry, **changes)
            if entry.capability_id == reg.DASHBOARD_REGISTRATION[0]
            else entry
            for entry in self.registry.entries
        ]
        return reg.ClosedAdapterRegistry(entries, self.registry._adapters)

    def test_entry_carries_the_native_values(self) -> None:
        entry = self._entry()
        self.assertEqual(entry.provider_model, reg.DASHBOARD_PROVIDER_MODEL)
        self.assertEqual(entry.provider_dependency_lock_model, NATIVE_LOCK)
        self.assertEqual(entry.provider_admission_model, "code_owned_closed_contract")
        self.assertEqual(entry.required_releases, ())
        self.assertEqual(entry.required_protocol, "direct-home-assistant-api-v1")
        self.assertEqual(entry.action, "update")
        self.assertEqual(entry.plan_operation, "update_dashboard")

    def test_every_mismatched_combination_is_refused(self) -> None:
        for field, value in (
            ("provider_model", "ha-mcp-dashboard-full-result-update-v1"),
            ("provider_model", reg.DASHBOARD_METADATA_PROVIDER_MODEL),
            ("provider_dependency_lock_model", "authoritative_ha_mcp_addon_shared_dependency"),
            ("provider_admission_model", "exact_reviewed_release_registry"),
            ("required_releases", ("8.1.1", "8.2.0")),
            ("required_protocol", "2025-03-26"),
            ("action", "delete"),
            ("plan_operation", "update_dashboard_metadata"),
            ("runtime_route", "direct"),
        ):
            with self.subTest(field=field, value=value):
                with self.assertRaises(reg.AdapterRegistryError):
                    self._rebuild(**{field: value})

    def test_no_other_entry_may_claim_the_dashboard_target(self) -> None:
        other = next(
            entry
            for entry in self.registry.entries
            if entry.capability_id == reg.DASHBOARD_METADATA_REGISTRATION[0]
        )
        entries = [
            dataclasses.replace(other, target_type="dashboard")
            if entry is other
            else entry
            for entry in self.registry.entries
        ]
        with self.assertRaises(reg.AdapterRegistryError):
            reg.ClosedAdapterRegistry(entries, self.registry._adapters)

    def test_the_dashboard_entry_cannot_retarget(self) -> None:
        with self.assertRaises(reg.AdapterRegistryError):
            self._rebuild(target_type="dashboard_metadata")

    def test_other_entries_keep_their_validation(self) -> None:
        native = self._entry()
        for entry in self.registry.entries:
            if entry.capability_id == native.capability_id:
                continue
            with self.subTest(capability=entry.capability_id):
                self.assertNotEqual(entry.provider_model, reg.DASHBOARD_PROVIDER_MODEL)
        # A non-direct entry may not borrow the native admission values.
        ha_mcp_backed = next(
            entry
            for entry in self.registry.entries
            if entry.provider_admission_model == "exact_reviewed_release_registry"
        )
        for changes in (
            {"provider_admission_model": "code_owned_closed_contract"},
            {"required_releases": ()},
            {"required_protocol": "direct-home-assistant-api-v1"},
        ):
            with self.subTest(changes=changes):
                entries = [
                    dataclasses.replace(entry, **changes)
                    if entry is ha_mcp_backed
                    else entry
                    for entry in self.registry.entries
                ]
                with self.assertRaises(reg.AdapterRegistryError):
                    reg.ClosedAdapterRegistry(entries, self.registry._adapters)


if __name__ == "__main__":
    unittest.main()
